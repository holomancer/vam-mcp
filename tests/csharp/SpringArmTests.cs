// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// P7-14, from P7-11's live runs (docs/evidence/p7-11-live-2026-10-09.json). The occlusion pull-in cast
// from the CAMERA toward the focus and moved the camera to the near face of the FIRST thing it hit --
// the obstacle nearest the CAMERA. That never clears anything standing between camera and subject:
// live, the camera went to the outside face of the locker-room wall (still 0/4 visible), and to the
// near side of a cube placed in front of the subject (still 0/4). A spring-arm casts the other way:
// FROM the focus OUT to the camera, and stops the camera before the first obstacle from the SUBJECT's
// side -- the obstacle nearest the subject -- which leaves nothing between them.
using SimpleJSON;
using UnityEngine;
using Xunit;

namespace VamMcp.Tests
{
    public class SpringArmTests
    {
        static JSONClass P(float x, float y, float z)
        {
            var p = new JSONClass();
            p["x"].AsFloat = x; p["y"].AsFloat = y; p["z"].AsFloat = z;
            return p;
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

        static Atom Add(VamWorld w, string uid, string type)
        {
            var a = new Atom { uid = uid, type = type };
            w.Controller.Stub_Atoms[uid] = a;
            return a;
        }

        // Camera 4 m in front of the focus along -z; default cast radius 0.06.
        static JSONClass PlaceArgs()
        {
            var args = new JSONClass();
            args["mode"] = "place";
            args["position"] = P(0f, 1.5f, -4f);
            args["lookAt"] = P(0f, 1.5f, 0f);
            var subj = new JSONArray();
            subj.Add(new JSONData("Girl"));
            args["subjects"] = subj;
            return args;
        }

        [Fact]
        public void The_spring_arm_casts_FROM_the_focus_OUT_toward_the_camera()
        {
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                Add(w, "Girl", "Person");

                w.Bridge.T_CameraOp(PlaceArgs());

                Assert.Equal(1.5f, Physics.Stub_LastSphereOrigin.y, 4);
                Assert.Equal(0f, Physics.Stub_LastSphereOrigin.z, 4);
                Assert.Equal(-1f, Physics.Stub_LastSphereDirection.z, 4);
            }
        }

        [Fact]
        public void The_camera_stops_on_the_SUBJECTS_side_of_the_obstacle_nearest_the_subject()
        {
            // Hit distances are measured FROM the focus. The sofa touches the cast sphere 1.0 m out, so
            // the camera goes 1.0 - radius = 0.94 m from the focus -- between sofa and subject. Casting
            // from the camera instead put it 2.94 m out: on the far side of the sofa, still blocked.
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                Add(w, "Girl", "Person");
                Atom sofa = Add(w, "Sofa", "CustomUnityAsset");
                Atom room = Add(w, "Room", "CustomUnityAsset");
                Physics.Stub_SphereCastAll = new[] { Hit("wall", room, 3.5f), Hit("seat", sofa, 1.0f) };

                JSONNode c = w.Bridge.T_CameraOp(PlaceArgs())["content"];

                Assert.True(c["pulledInForOcclusion"].AsBool);
                Assert.Equal("Sofa", c["blockedByAtom"].Value);
                Assert.Equal(-0.94f, c["placed"]["z"].AsFloat, 4);
                Assert.False(c["noClearShot"].AsBool);
            }
        }

        [Fact]
        public void The_subjects_OWN_colliders_around_the_focus_are_passed_through()
        {
            // The focus usually sits INSIDE the subject (hip, chest), so the outward cast meets her body
            // first. Those hits are the subject, not obstacles.
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                Atom girl = Add(w, "Girl", "Person");
                Atom sofa = Add(w, "Sofa", "CustomUnityAsset");
                Physics.Stub_SphereCastAll = new[] { Hit("seat", sofa, 1.0f), Hit("hip", girl, 0.1f) };

                JSONNode c = w.Bridge.T_CameraOp(PlaceArgs())["content"];

                Assert.Equal("Sofa", c["blockedByAtom"].Value);
                Assert.Equal(-0.94f, c["placed"]["z"].AsFloat, 4);
            }
        }

        [Fact]
        public void An_obstacle_too_close_to_the_subject_is_NO_CLEAR_SHOT_and_the_camera_stays_put()
        {
            // 0.1 m out leaves no room for a camera (MinFocusDistance 0.15): nowhere on this line sees
            // the subject. A pull-in cannot help -- parked at the minimum the camera straddled the
            // obstacle, and EmbeddedAt then pushed it out the far side (review of dca7ab6). So the
            // camera stays where it was asked to be, and the reply says why the shot is blocked.
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                Add(w, "Girl", "Person");
                Atom sofa = Add(w, "Sofa", "CustomUnityAsset");
                Physics.Stub_SphereCastAll = new[] { Hit("seat", sofa, 0.1f) };

                JSONNode c = w.Bridge.T_CameraOp(PlaceArgs())["content"];

                Assert.True(c["noClearShot"].AsBool);
                Assert.False(c["pulledInForOcclusion"].AsBool);
                Assert.Equal("Sofa", c["blockedByAtom"].Value);
                Assert.Equal(-4f, c["placed"]["z"].AsFloat, 4);
            }
        }

        [Fact]
        public void NO_CLEAR_SHOT_is_withdrawn_when_the_final_shot_SEES_the_subject_anyway()
        {
            // A thin pole near the axis: the cast meets it, yet the key point is in sight.
            using (var w = new VamWorld())
            {
                Camera cam = w.StageCameraRig();
                cam.Stub_ViewportPoint = new Vector3(0.5f, 0.5f, 3f);
                Add(w, "Girl", "Person");
                Atom pole = Add(w, "Pole", "CustomUnityAsset");
                Physics.Stub_SphereCastAll = new[] { Hit("pole", pole, 0.1f) };
                JSONClass args = PlaceArgs();
                var keys = new JSONArray();
                keys.Add(P(0f, 1.6f, 0f));
                args["keyPoints"] = keys;

                JSONNode c = w.Bridge.T_CameraOp(args)["content"];

                Assert.Equal(1, c["visibleKeyPoints"].AsInt);
                Assert.False(c["noClearShot"].AsBool);
            }
        }

        [Fact]
        public void A_pulled_in_camera_is_NOT_pushed_back_out_toward_the_obstacle()
        {
            // EmbeddedAt's escape moves AWAY from the subject -- after a pull-in, that is straight back
            // toward the obstacle the camera was just placed in front of. The spring-arm placement is
            // already clear of everything the sweep met.
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                Add(w, "Girl", "Person");
                Atom sofa = Add(w, "Sofa", "CustomUnityAsset");
                Physics.Stub_SphereCastAll = new[] { Hit("seat", sofa, 1.0f) };
                var cushion = new Collider { name = "cushion" };
                cushion.Stub_Parent = sofa;
                Physics.Stub_OverlapColliders = new[] { cushion };

                JSONNode c = w.Bridge.T_CameraOp(PlaceArgs())["content"];

                Assert.Equal(-0.94f, c["placed"]["z"].AsFloat, 4);
            }
        }

        [Fact]
        public void A_wall_the_focus_sphere_STARTS_in_is_found_by_a_ray_along_the_arm()
        {
            // Unity reports a collider the sweep starts overlapping once, at distance 0, and never
            // again. A wall within a radius of the focus, between subject and camera, was dropped.
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                Add(w, "Girl", "Person");
                Atom room = Add(w, "Room", "CustomUnityAsset");
                Physics.Stub_SphereCastAll = new[] { Hit("wall", room, 0f) };
                Physics.Stub_RaycastAll = new[] { Hit("wall", room, 0.5f) };

                JSONNode c = w.Bridge.T_CameraOp(PlaceArgs())["content"];

                // The ray starts AT THE FOCUS and runs out toward the camera, the full 4 m (no key
                // points, so it is the only ray). From the camera it would be the bug P7-14 removed.
                Assert.Single(Physics.Stub_Rays);
                Assert.Equal(1.5f, Physics.Stub_Rays[0].Origin.y, 4);
                Assert.Equal(0f, Physics.Stub_Rays[0].Origin.z, 4);
                Assert.Equal(-1f, Physics.Stub_Rays[0].Direction.z, 4);
                Assert.Equal(4f, Physics.Stub_Rays[0].MaxDistance, 4);
                Assert.True(c["pulledInForOcclusion"].AsBool);
                Assert.Equal("Room", c["blockedByAtom"].Value);
                // A ray reports the SURFACE (0.5 m); a sweep reports the sphere's CENTRE at contact,
                // a radius short of it. Converted, the camera keeps the same 2r clearance either
                // way: 0.5 - 0.06 - 0.06 = 0.38 m from the focus.
                Assert.Equal(-0.38f, c["placed"]["z"].AsFloat, 4);
            }
        }

        [Fact]
        public void A_wall_the_focus_sphere_starts_in_but_that_is_BEHIND_the_subject_is_no_obstacle()
        {
            // Her back is on the wall and the camera is in front: the ray toward the camera meets
            // nothing.
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                Add(w, "Girl", "Person");
                Atom room = Add(w, "Room", "CustomUnityAsset");
                Physics.Stub_SphereCastAll = new[] { Hit("wall", room, 0f) };

                JSONNode c = w.Bridge.T_CameraOp(PlaceArgs())["content"];

                Assert.False(c["pulledInForOcclusion"].AsBool);
                Assert.Equal(-4f, c["placed"]["z"].AsFloat, 4);
            }
        }

        [Fact]
        public void The_SUBJECTS_own_start_overlap_needs_no_ray_and_never_blocks()
        {
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                Atom girl = Add(w, "Girl", "Person");
                Physics.Stub_SphereCastAll = new[] { Hit("hip", girl, 0f) };
                Physics.Stub_RaycastAll = new[] { Hit("skin", girl, 0.12f) };

                JSONNode c = w.Bridge.T_CameraOp(PlaceArgs())["content"];

                Assert.False(c["pulledInForOcclusion"].AsBool);
                Assert.Equal(-4f, c["placed"]["z"].AsFloat, 4);
                Assert.Equal(0, Physics.Stub_RaycastCalls);   // her own body never costs a ray
            }
        }

        [Fact]
        public void An_IGNORED_wall_the_focus_sphere_starts_in_costs_no_ray()
        {
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                Add(w, "Girl", "Person");
                Atom room = Add(w, "Room", "CustomUnityAsset");
                Physics.Stub_SphereCastAll = new[] { Hit("wall", room, 0f) };
                JSONClass args = PlaceArgs();
                var ignore = new JSONArray();
                ignore.Add(new JSONData("Room"));
                args["ignore"] = ignore;

                w.Bridge.T_CameraOp(args);

                Assert.Equal(0, Physics.Stub_RaycastCalls);
            }
        }

        [Fact]
        public void A_NEARER_obstacle_from_the_sweep_beats_the_ray_on_a_start_overlap_wall()
        {
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                Add(w, "Girl", "Person");
                Atom room = Add(w, "Room", "CustomUnityAsset");
                Atom sofa = Add(w, "Sofa", "CustomUnityAsset");
                Physics.Stub_SphereCastAll = new[] { Hit("wall", room, 0f), Hit("seat", sofa, 0.3f) };
                Physics.Stub_RaycastAll = new[] { Hit("wall", room, 0.5f) };

                JSONNode c = w.Bridge.T_CameraOp(PlaceArgs())["content"];

                Assert.Equal("Sofa", c["blockedByAtom"].Value);
                Assert.Equal(-0.24f, c["placed"]["z"].AsFloat, 4);
            }
        }

        [Fact]
        public void The_sweep_stops_a_RADIUS_short_of_the_camera()
        {
            // The sphere's leading edge then reaches the camera exactly; a wall just BEHIND the camera
            // is never touched, so it is never blamed.
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                Add(w, "Girl", "Person");

                w.Bridge.T_CameraOp(PlaceArgs());

                Assert.Equal(3.94f, Physics.Stub_LastSphereMaxDistance, 4);
            }
        }

        [Fact]
        public void View_set_rows_carry_the_pull_in_and_no_clear_shot_verdicts()
        {
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                Add(w, "Girl", "Person");
                Atom sofa = Add(w, "Sofa", "CustomUnityAsset");
                Physics.Stub_SphereCastAll = new[] { Hit("seat", sofa, 0.1f) };
                var args = new JSONClass();
                args["mode"] = "view-set";
                var subj = new JSONArray();
                subj.Add(new JSONData("Girl"));
                args["subjects"] = subj;
                var keys = new JSONArray();
                keys.Add(P(0f, 1.6f, 0f));
                args["keyPoints"] = keys;
                var angles = new JSONArray();
                angles.Add(new JSONData("front"));
                args["angles"] = angles;

                JSONNode row = w.Bridge.T_CameraOp(args)["content"]["angles"][0];

                Assert.True(row["noClearShot"].AsBool);
                Assert.False(row["pulledInForOcclusion"].AsBool);
            }
        }

        [Fact]
        public void A_view_set_row_says_when_its_camera_was_PULLED_IN()
        {
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                Add(w, "Girl", "Person");
                Atom sofa = Add(w, "Sofa", "CustomUnityAsset");
                Physics.Stub_SphereCastAll = new[] { Hit("seat", sofa, 1.0f) };
                var args = new JSONClass();
                args["mode"] = "view-set";
                var subj = new JSONArray();
                subj.Add(new JSONData("Girl"));
                args["subjects"] = subj;
                var keys = new JSONArray();
                keys.Add(P(0f, 1.6f, 0f));
                args["keyPoints"] = keys;
                var angles = new JSONArray();
                angles.Add(new JSONData("front"));
                args["angles"] = angles;
                // G-040: 3 m out, so the 1 m hit is really between the aim and the camera (the fit
                // alone stands this camera 0.2 m off, and a "pull-in" to where it already was is
                // no move -- reported as none since every move now carries its reason).
                args["distance"].AsFloat = 3f;

                JSONNode row = w.Bridge.T_CameraOp(args)["content"]["angles"][0];

                Assert.True(row["pulledInForOcclusion"].AsBool);
                Assert.False(row["noClearShot"].AsBool);
            }
        }

        [Fact]
        public void A_clear_line_is_not_pulled_in_and_has_a_clear_shot()
        {
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                Add(w, "Girl", "Person");

                JSONNode c = w.Bridge.T_CameraOp(PlaceArgs())["content"];

                Assert.False(c["pulledInForOcclusion"].AsBool);
                Assert.False(c["noClearShot"].AsBool);
                Assert.Equal(-4f, c["placed"]["z"].AsFloat, 4);
            }
        }
    }
}
