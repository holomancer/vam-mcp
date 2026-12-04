// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// G-033: frame an atom BY NAME. Spec docs/superpowers/specs/2026-11-27-camera-framing-design.md.
//
// Live 2026-11-27: a frame on the `head` and foot body parts put the CROWN on the top edge with the
// hair cut off, at scale 1 and at 4.5x -- the `head` body part sits at the jaw and nothing added
// headroom. `subject` takes the key points from the atom's own ANATOMY (never its handle bodies),
// adds a headroom point above the head scaled with the subject, and fits in the camera plane.
using System.Collections.Generic;
using SimpleJSON;
using UnityEngine;
using Xunit;

namespace VamMcp.Tests
{
    public class CameraSubjectTests
    {
        internal static JSONClass P(float x, float y, float z)
        {
            var p = new JSONClass();
            p["x"].AsFloat = x; p["y"].AsFloat = y; p["z"].AsFloat = z;
            return p;
        }

        internal static Rigidbody Rb(string name, float x, float y, float z)
        {
            return new Rigidbody { name = name, position = new Vector3(x, y, z) };
        }

        // A standing Person at the origin, plus the two HANDLE bodies VaM really lists among the
        // linkable ones (live fixture live-shapes-posing-2026-11-16.json): the root `control` at the
        // floor and a held `lHandControl` far off the body.
        internal static Atom StagePerson(VamWorld w, string uid, float scale)
        {
            var atom = new Atom { uid = uid, type = "Person" };
            atom.linkableRigidbodies = new[]
            {
                Rb("control", 0f, 0f, 0f),
                Rb("lHandControl", 0.3f, 2.5f, 0f),
                Rb("head", 0f, 1.6f, 0f),
                Rb("neck", 0f, 1.5f, 0f),
                Rb("chest", 0f, 1.35f, 0f),
                Rb("lShldr", 0.2f, 1.4f, 0f),
                Rb("rShldr", -0.2f, 1.4f, 0f),
                Rb("hip", 0f, 1.0f, 0f),
                Rb("lShin", 0.1f, 0.5f, 0f),
                Rb("rShin", -0.1f, 0.5f, 0f),
                Rb("lFoot", 0.1f, 0.05f, 0f),
                Rb("rFoot", -0.1f, 0.05f, 0f),
            };
            if (scale != 1f)
            {
                var rescale = new JSONStorable();
                rescale.Stub_FloatParams["scale"] = new JSONStorableFloat { val = scale };
                atom.Stub_Storables["rescaleObject"] = rescale;
            }
            w.Controller.Stub_Atoms[uid] = atom;
            return atom;
        }

        internal static JSONClass Frame(string subject)
        {
            var a = new JSONClass();
            a["mode"] = "frame";
            a["subject"] = subject;
            return a;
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
            Assert.Equal(category, r["category"].Value);
            return r;
        }

        static JSONNode Row(JSONNode c, string part)
        {
            JSONNode rows = c["keyPoints"];
            for (int i = 0; i < rows.Count; i++)
                if (rows[i]["part"].Value == part) return rows[i];
            return null;
        }

        static List<string> Parts(JSONNode c)
        {
            var names = new List<string>();
            JSONNode rows = c["keyPoints"];
            for (int i = 0; i < rows.Count; i++) names.Add(rows[i]["part"].Value);
            return names;
        }

        [Fact]
        public void A_subject_frame_scores_its_body_parts_not_its_handles()
        {
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                StagePerson(w, "Girl", 1f);
                JSONNode c = Ok(w, Frame("Girl"));
                List<string> parts = Parts(c);
                Assert.DoesNotContain("control", parts);
                Assert.DoesNotContain("lHandControl", parts);
                Assert.Contains("head", parts);
                Assert.Contains("lFoot", parts);
                Assert.Equal("Girl", c["subject"].Value);
                Assert.Equal("full", c["shot"].Value);
            }
        }

        [Fact]
        public void Headroom_sits_0_24_above_the_head_along_neck_to_head()
        {
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                StagePerson(w, "Girl", 1f);
                JSONNode c = Ok(w, Frame("Girl"));
                JSONNode h = Row(c, "headroom");
                Assert.NotNull(h);
                Assert.Equal(0f, h["point"]["x"].AsFloat, 4);
                Assert.Equal(1.84f, h["point"]["y"].AsFloat, 4);
                Assert.Equal(0.24f, c["headroomM"].AsFloat, 4);
                Assert.Equal(1f, c["subjectScale"].AsFloat, 4);
            }
        }

        [Fact]
        public void Headroom_scales_with_the_subject()
        {
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                StagePerson(w, "Giant", 4.5f);
                JSONNode c = Ok(w, Frame("Giant"));
                Assert.Equal(4.5f, c["subjectScale"].AsFloat, 4);
                Assert.Equal(1.08f, c["headroomM"].AsFloat, 4);
                Assert.Equal(2.68f, Row(c, "headroom")["point"]["y"].AsFloat, 4);
            }
        }

        [Fact]
        public void Headroom_follows_a_lying_head()
        {
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                var atom = new Atom { uid = "Lying", type = "Person" };
                atom.linkableRigidbodies = new[]
                {
                    Rb("neck", 0f, 0.3f, 0f), Rb("head", 0.1f, 0.3f, 0f), Rb("hip", -0.6f, 0.3f, 0f),
                };
                w.Controller.Stub_Atoms["Lying"] = atom;
                JSONNode h = Row(Ok(w, Frame("Lying")), "headroom");
                Assert.Equal(0.34f, h["point"]["x"].AsFloat, 4);
                Assert.Equal(0.3f, h["point"]["y"].AsFloat, 4);
            }
        }

        [Fact]
        public void Without_a_neck_headroom_is_world_up()
        {
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                var atom = new Atom { uid = "Bust", type = "Person" };
                atom.linkableRigidbodies = new[] { Rb("head", 0.5f, 1.2f, 0f), Rb("chest", 0.5f, 1f, 0f) };
                w.Controller.Stub_Atoms["Bust"] = atom;
                JSONNode h = Row(Ok(w, Frame("Bust")), "headroom");
                Assert.Equal(0.5f, h["point"]["x"].AsFloat, 4);
                Assert.Equal(1.44f, h["point"]["y"].AsFloat, 4);
            }
        }

        [Fact]
        public void Face_shot_frames_head_and_neck_only()
        {
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                StagePerson(w, "Girl", 1f);
                JSONClass a = Frame("Girl");
                a["shot"] = "face";
                JSONNode c = Ok(w, a);
                Assert.Equal(new List<string> { "head", "neck", "headroom" }, Parts(c));
                Assert.Equal("head", c["shotParts"][0].Value);
                Assert.Equal("neck", c["shotParts"][1].Value);
                Assert.Equal(2, c["shotParts"].Count);
            }
        }

        [Fact]
        public void Each_shot_size_takes_its_own_parts()
        {
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                StagePerson(w, "Girl", 1f);
                JSONClass chest = Frame("Girl");
                chest["shot"] = "chest";
                Assert.Equal(new List<string> { "head", "neck", "chest", "lShldr", "rShldr", "headroom" },
                             Parts(Ok(w, chest)));
                JSONClass waist = Frame("Girl");
                waist["shot"] = "waist";
                Assert.Equal(new List<string> { "head", "neck", "chest", "lShldr", "rShldr", "hip",
                                                "headroom" }, Parts(Ok(w, waist)));
                JSONClass cowboy = Frame("Girl");
                cowboy["shot"] = "cowboy";
                Assert.Equal(new List<string> { "head", "neck", "chest", "lShldr", "rShldr", "hip",
                                                "lShin", "rShin", "headroom" }, Parts(Ok(w, cowboy)));
            }
        }

        [Fact]
        public void An_unknown_shot_is_refused()
        {
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                StagePerson(w, "Girl", 1f);
                JSONClass a = Frame("Girl");
                a["shot"] = "medium";
                Assert.Contains("shot", Refused(w, a, "bad_request")["error"].Value);
            }
        }

        [Fact]
        public void A_face_shot_on_an_atom_without_a_head_is_refused_and_full_frames_the_object()
        {
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                var cube = new Atom { uid = "Cube", type = "Cube" };
                cube.linkableRigidbodies = new[] { Rb("object", 1f, 0.5f, 1f), Rb("control", 1f, 0f, 1f) };
                w.Controller.Stub_Atoms["Cube"] = cube;
                JSONClass face = Frame("Cube");
                face["shot"] = "face";
                Assert.Contains("head", Refused(w, face, "bad_request")["error"].Value);
                JSONNode c = Ok(w, Frame("Cube"));
                Assert.Equal(new List<string> { "object" }, Parts(c));
                Assert.Equal(0f, c["headroomM"].AsFloat, 4);
            }
        }

        [Fact]
        public void A_subject_with_no_body_parts_is_refused()
        {
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                w.Controller.Stub_Atoms["Empty"] = new Atom { uid = "Empty", type = "Empty" };
                Refused(w, Frame("Empty"), "bad_request");
            }
        }

        [Fact]
        public void An_unknown_subject_is_not_found()
        {
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                Refused(w, Frame("Nobody"), "not_found");
            }
        }

        [Fact]
        public void Shot_with_keyPoints_is_refused_and_shot_without_subject_is_refused()
        {
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                StagePerson(w, "Girl", 1f);
                JSONClass a = Frame("Girl");
                a["shot"] = "face";
                var keys = new JSONArray();
                keys.Add(P(0f, 1f, 0f));
                a["keyPoints"] = keys;
                Assert.Contains("keyPoints", Refused(w, a, "bad_request")["error"].Value);

                var b = new JSONClass();
                b["mode"] = "frame";
                b["shot"] = "face";
                b["keyPoints"] = keys;
                Assert.Contains("subject", Refused(w, b, "bad_request")["error"].Value);
            }
        }

        [Fact]
        public void The_fit_recentres_the_aim_on_the_box_with_headroom()
        {
            using (var w = new VamWorld())
            {
                Camera cam = w.StageCameraRig();
                cam.fieldOfView = 60f;
                StagePerson(w, "Girl", 1f);
                JSONNode c = Ok(w, Frame("Girl"));
                Assert.Equal("subjectShot", c["lookAtSource"].Value);
                // Box: feet 0.05 to headroom 1.84 -> centre 0.945; widest |x| 0.2 < half-height.
                Assert.Equal(0.945f, c["lookAt"]["y"].AsFloat, 3);
                Assert.Equal(0f, c["lookAt"]["x"].AsFloat, 3);
                // half 0.895 x margin 1.25 / tan(30 deg).
                Assert.Equal(1.9377f, c["fitDistance"].AsFloat, 3);
            }
        }

        [Fact]
        public void The_subject_never_occludes_itself()
        {
            using (var w = new VamWorld())
            {
                Camera cam = w.StageCameraRig();
                cam.Stub_ViewportPoint = new Vector3(0.5f, 0.5f, 3f);
                Atom girl = StagePerson(w, "Girl", 1f);
                var col = new Collider { name = "skin" };
                col.Stub_Parent = girl;
                var hit = new RaycastHit { collider = col, distance = 1f };
                Physics.Stub_RaycastAll = new[] { hit };
                JSONNode c = Ok(w, Frame("Girl"));
                Assert.True(c["allVisible"].AsBool, c.ToString(""));
            }
        }

        // ---- place / orbit, and one-part focus (Task 2) -------------------------------------------

        [Fact]
        public void Orbit_with_a_subject_aims_at_its_parts_centre()
        {
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                StagePerson(w, "Girl", 1f);
                var a = new JSONClass();
                a["mode"] = "orbit";
                a["subject"] = "Girl";
                a["distance"].AsFloat = 3f;
                JSONNode c = Ok(w, a);
                Assert.Equal("keyPointsCentre", c["lookAtSource"].Value);
                // World box of the parts (no crown on an orbit: part 2): y 0.05 to 1.6.
                Assert.Equal(0.825f, c["lookAt"]["y"].AsFloat, 3);
                Assert.Equal("Girl", c["subject"].Value);
            }
        }

        internal static void GiveController(Atom atom, string name, Rigidbody drives, Vector3 handle)
        {
            var fc = new FreeControllerV3 { name = name, followWhenOffRB = drives };
            fc.transform.position = handle;
            var list = new List<FreeControllerV3>();
            if (atom.freeControllers != null) list.AddRange(atom.freeControllers);
            list.Add(fc);
            atom.freeControllers = list.ToArray();
        }

        [Fact]
        public void Controller_focus_frames_the_body_it_drives()
        {
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                Atom girl = StagePerson(w, "Girl", 1f);
                var hand = Rb("lHand", 0.5f, 1.1f, 0.2f);
                GiveController(girl, "lHandControl", hand, new Vector3(0.3f, 2.5f, 0f));
                JSONClass a = Frame("Girl");
                a["controller"] = "lHandControl";
                JSONNode c = Ok(w, a);
                Assert.Equal("lHandControl", c["focus"].Value);
                // Part 2 (L2): a driven body the list does not name says so.
                Assert.Equal("drivenBody", c["focusFrom"].Value);
                Assert.Equal(new List<string> { "lHandControl" }, Parts(c));
                Assert.Equal(1.1f, c["lookAt"]["y"].AsFloat, 4);
                Assert.Equal(0f, c["headroomM"].AsFloat, 4);
                // One point: the fit is the 0.16 m floor (camera fov 60 default), margin ignored.
                Assert.Equal(0.16f / Mathf.Tan(30f * Mathf.Deg2Rad), c["fitDistance"].AsFloat, 3);
            }
        }

        [Fact]
        public void Controller_without_a_body_falls_back_to_its_handle_and_says_so()
        {
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                Atom girl = StagePerson(w, "Girl", 1f);
                GiveController(girl, "lHandControl", null, new Vector3(0.3f, 2.5f, 0f));
                JSONClass a = Frame("Girl");
                a["controller"] = "lHandControl";
                JSONNode c = Ok(w, a);
                Assert.Equal("handle", c["focusFrom"].Value);
                Assert.Equal(2.5f, c["lookAt"]["y"].AsFloat, 4);
            }
        }

        [Fact]
        public void BodyPart_focus_frames_that_part_scaled_with_the_subject()
        {
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                StagePerson(w, "Giant", 4.5f);
                JSONClass a = Frame("Giant");
                a["bodyPart"] = "lFoot";
                JSONNode c = Ok(w, a);
                Assert.Equal("lFoot", c["focus"].Value);
                Assert.Equal(new List<string> { "lFoot" }, Parts(c));
                Assert.Equal(0.05f, c["lookAt"]["y"].AsFloat, 4);
                Assert.Equal(0.16f * 4.5f / Mathf.Tan(30f * Mathf.Deg2Rad), c["fitDistance"].AsFloat, 3);
            }
        }

        [Fact]
        public void A_handle_body_is_not_a_body_part()
        {
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                StagePerson(w, "Girl", 1f);
                JSONClass a = Frame("Girl");
                a["bodyPart"] = "lHandControl";
                Refused(w, a, "not_found");
            }
        }

        [Fact]
        public void Controller_and_bodyPart_together_are_refused_and_focus_with_shot_is_refused()
        {
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                StagePerson(w, "Girl", 1f);
                JSONClass a = Frame("Girl");
                a["controller"] = "lHandControl";
                a["bodyPart"] = "lFoot";
                Refused(w, a, "bad_request");
                JSONClass b = Frame("Girl");
                b["bodyPart"] = "lFoot";
                b["shot"] = "face";
                Refused(w, b, "bad_request");
            }
        }

        [Fact]
        public void An_unknown_controller_or_part_is_not_found()
        {
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                StagePerson(w, "Girl", 1f);
                JSONClass a = Frame("Girl");
                a["controller"] = "tailControl";
                Refused(w, a, "not_found");
                JSONClass b = Frame("Girl");
                b["bodyPart"] = "tail";
                Refused(w, b, "not_found");
            }
        }

        [Theory]
        [InlineData("get", "shot", "face")]
        [InlineData("reset", "bodyPart", "head")]
        [InlineData("get", "facing", "subject")]
        public void Framing_arguments_on_get_or_reset_are_refused(string mode, string key, string val)
        {
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                StagePerson(w, "Girl", 1f);
                var a = new JSONClass();
                a["mode"] = mode;
                a["subject"] = "Girl";
                a[key] = val;
                Refused(w, a, "bad_request");
            }
        }

        // ---- facing (Task 3) ------------------------------------------------------------------------

        [Fact]
        public void Facing_subject_turns_yaw_zero_to_her_front()
        {
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                // lShldr at +x, rShldr at -x: right = -x, front = right x up = -z.
                StagePerson(w, "Girl", 1f);
                JSONClass a = Frame("Girl");
                a["facing"] = "subject";
                JSONNode c = Ok(w, a);
                Assert.Equal("subject", c["facing"].Value);
                Assert.Equal(180f, c["facingYaw"].AsFloat, 3);
                Assert.False(c["facingFallback"].AsBool);
                Assert.True(c["placed"]["z"].AsFloat < -1f, c["placed"].ToString(""));
                Assert.Equal(0f, c["placed"]["x"].AsFloat, 3);
            }
        }

        [Fact]
        public void Facing_subject_adds_the_callers_yaw()
        {
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                StagePerson(w, "Girl", 1f);
                JSONClass a = Frame("Girl");
                a["facing"] = "subject";
                a["yaw"].AsFloat = 90f;
                JSONNode c = Ok(w, a);
                // World yaw 270: the camera stands at -x.
                Assert.True(c["placed"]["x"].AsFloat < -1f, c["placed"].ToString(""));
            }
        }

        [Fact]
        public void World_facing_is_the_default_and_reported()
        {
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                StagePerson(w, "Girl", 1f);
                JSONNode c = Ok(w, Frame("Girl"));
                Assert.Equal("world", c["facing"].Value);
                Assert.True(c["placed"]["z"].AsFloat > 1f);
            }
        }

        [Fact]
        public void No_shoulders_falls_back_to_world_and_says_so()
        {
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                var atom = new Atom { uid = "Bust", type = "Person" };
                atom.linkableRigidbodies = new[] { Rb("head", 0f, 1.2f, 0f), Rb("chest", 0f, 1f, 0f) };
                w.Controller.Stub_Atoms["Bust"] = atom;
                JSONClass a = Frame("Bust");
                a["facing"] = "subject";
                JSONNode c = Ok(w, a);
                Assert.True(c["facingFallback"].AsBool);
                Assert.Equal(0f, c["facingYaw"].AsFloat, 3);
                // World yaw 0: the camera in front of the bust along +z (a short fit, ~0.48 m).
                Assert.True(c["placed"]["z"].AsFloat > 0.3f, c["placed"].ToString(""));
            }
        }

        [Fact]
        public void Facing_on_place_and_facing_subject_without_subject_and_an_unknown_facing_are_refused()
        {
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                StagePerson(w, "Girl", 1f);
                var a = new JSONClass();
                a["mode"] = "place";
                a["subject"] = "Girl";
                a["position"] = P(0f, 1f, 3f);
                a["facing"] = "subject";
                Refused(w, a, "bad_request");
                var b = new JSONClass();
                b["mode"] = "orbit";
                b["lookAt"] = P(0f, 1f, 0f);
                b["facing"] = "subject";
                Assert.Contains("subject", Refused(w, b, "bad_request")["error"].Value);
                JSONClass d = Frame("Girl");
                d["facing"] = "body";
                Refused(w, d, "bad_request");
            }
        }

        // ---- topFrac (Task 4) -----------------------------------------------------------------------

        static JSONClass Thumb(string subject, float topFrac)
        {
            JSONClass a = Frame(subject);
            a["topFrac"].AsFloat = topFrac;
            return a;
        }

        [Fact]
        public void TopFrac_keeps_the_top_fraction_and_does_not_score_the_legs()
        {
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                StagePerson(w, "Girl", 1f);
                JSONNode c = Ok(w, Thumb("Girl", 0.58f));
                // Box 0.05..1.84; the top 0.58 starts at 1.84 - 0.58 x 1.79 = 0.8018.
                Assert.Equal(new List<string> { "head", "neck", "chest", "lShldr", "rShldr", "hip",
                                                "headroom" }, Parts(c));
                Assert.Equal(4, c["croppedParts"].AsInt);
                Assert.Equal(0.58f, c["topFrac"].AsFloat, 4);
                Assert.Equal((0.8018f + 1.84f) / 2f, c["lookAt"]["y"].AsFloat, 3);
            }
        }

        [Fact]
        public void TopFrac_centres_on_the_hip_horizontally()
        {
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                Atom girl = StagePerson(w, "Girl", 1f);
                foreach (Rigidbody rb in girl.linkableRigidbodies)
                    if (rb.name == "hip") rb.position = new Vector3(0.1f, 1f, 0f);
                Assert.Equal(0f, Ok(w, Frame("Girl"))["lookAt"]["x"].AsFloat, 3);
                Assert.Equal(0.1f, Ok(w, Thumb("Girl", 0.58f))["lookAt"]["x"].AsFloat, 3);
            }
        }

        [Theory]
        [InlineData(0f)]
        [InlineData(-0.5f)]
        [InlineData(1.5f)]
        public void TopFrac_out_of_range_is_refused(float topFrac)
        {
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                StagePerson(w, "Girl", 1f);
                Assert.Contains("topFrac", Refused(w, Thumb("Girl", topFrac), "bad_request")["error"].Value);
            }
        }

        [Fact]
        public void TopFrac_with_lookAt_or_on_orbit_is_refused()
        {
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                StagePerson(w, "Girl", 1f);
                JSONClass a = Thumb("Girl", 0.5f);
                a["lookAt"] = P(0f, 1f, 0f);
                Assert.Contains("lookAt", Refused(w, a, "bad_request")["error"].Value);
                JSONClass b = Thumb("Girl", 0.5f);
                b["mode"] = "orbit";
                Refused(w, b, "bad_request");
            }
        }

        [Fact]
        public void TopFrac_one_is_the_whole_shot()
        {
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                StagePerson(w, "Girl", 1f);
                JSONNode c = Ok(w, Thumb("Girl", 1f));
                Assert.Equal("0", c["croppedParts"].Value);
                Assert.Equal(1f, c["topFrac"].AsFloat, 4);
                Assert.Equal(0.945f, c["lookAt"]["y"].AsFloat, 3);
            }
        }

        // ---- view-set (Task 5) ----------------------------------------------------------------------

        internal static JSONClass ViewSet(string subject, params string[] angles)
        {
            var a = new JSONClass();
            a["mode"] = "view-set";
            a["subject"] = subject;
            var arr = new JSONArray();
            foreach (string n in angles) arr.Add(new JSONData(n));
            a["angles"] = arr;
            return a;
        }

        [Fact]
        public void View_set_fits_the_subject_per_angle()
        {
            using (var w = new VamWorld())
            {
                Camera cam = w.StageCameraRig();
                cam.fieldOfView = 60f;
                StagePerson(w, "Girl", 1f);
                JSONNode c = Ok(w, ViewSet("Girl", "front", "right"));
                Assert.Equal("subjectShot", c["lookAtSource"].Value);
                Assert.Equal("Girl", c["subject"].Value);
                Assert.Equal(0.24f, c["headroomM"].AsFloat, 4);
                for (int i = 0; i < 2; i++)
                {
                    JSONNode row = c["angles"][i];
                    Assert.Equal(0.945f, row["lookAt"]["y"].AsFloat, 3);
                    Assert.Equal(1.9377f, row["fitDistance"].AsFloat, 3);
                    // Ten body parts plus the headroom point.
                    Assert.Equal(11, row["totalKeyPoints"].AsInt);
                }
            }
        }

        [Fact]
        public void View_set_topFrac_cuts_each_angle()
        {
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                StagePerson(w, "Girl", 1f);
                JSONClass a = ViewSet("Girl", "front");
                a["topFrac"].AsFloat = 0.58f;
                JSONNode row = Ok(w, a)["angles"][0];
                Assert.Equal(7, row["totalKeyPoints"].AsInt);
                Assert.Equal(4, row["croppedParts"].AsInt);
            }
        }

        [Fact]
        public void View_set_angles_turn_with_facing_subject()
        {
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                StagePerson(w, "Girl", 1f);
                JSONClass a = ViewSet("Girl", "front", "back");
                a["facing"] = "subject";
                JSONNode c = Ok(w, a);
                Assert.Equal(180f, c["angles"][0]["yaw"].AsFloat, 3);
                Assert.Equal(0f, c["angles"][1]["yaw"].AsFloat % 360f, 3);
                Assert.Equal(180f, c["facingYaw"].AsFloat, 3);
            }
        }

        // ---- review-focus inputs ----------------------------------------------------------------

        [Fact]
        public void An_inactive_body_is_not_framed()
        {
            // Live finding F4: a female's Gen2/Gen3 bodies sit on inactive GameObjects and read
            // (0,0,0) -- one such point in a full shot would frame the world origin.
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                Atom girl = StagePerson(w, "Girl", 1f);
                var gen = Rb("Gen2", 0f, 0f, 0f);
                gen.gameObject.Stub_ActiveInHierarchy = false;
                var bodies = new List<Rigidbody>(girl.linkableRigidbodies);
                bodies.Add(gen);
                girl.linkableRigidbodies = bodies.ToArray();
                JSONNode c = Ok(w, Frame("Girl"));
                Assert.DoesNotContain("Gen2", Parts(c));
                Assert.Equal(0.945f, c["lookAt"]["y"].AsFloat, 3);
            }
        }

        [Fact]
        public void A_subject_with_keyPoints_is_still_reported()
        {
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                StagePerson(w, "Girl", 1f);
                JSONClass a = Frame("Girl");
                var keys = new JSONArray();
                keys.Add(P(0f, 1f, 0f));
                a["keyPoints"] = keys;
                JSONNode c = Ok(w, a);
                Assert.Equal("Girl", c["subject"].Value);
                Assert.Equal("keyPointsCentre", c["lookAtSource"].Value);
            }
        }

        [Fact]
        public void Get_measures_the_subjects_height_on_its_anatomy_not_its_handles()
        {
            // One meaning of subject: get's height used to include the root `control` at the floor
            // and a held handle at 2.5 m.
            using (var w = new VamWorld())
            {
                Camera cam = w.StageCameraRig();
                cam.transform.position = new Vector3(0f, 1f, 3f);
                StagePerson(w, "Girl", 1f);
                var a = new JSONClass();
                a["mode"] = "get";
                a["subject"] = "Girl";
                JSONNode rel = Ok(w, a)["subjectRelative"];
                // Anatomy spans the feet (0.05) to the head (1.6).
                Assert.Equal(1.55f, rel["subjectHeightM"].AsFloat, 3);
            }
        }

        // ---- review round (minors) ------------------------------------------------------------

        [Fact]
        public void A_view_set_capture_fits_the_subject_per_angle_too()
        {
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                StagePerson(w, "Girl", 1f);
                JSONClass a = ViewSet("Girl", "front", "back");
                a["path"] = w.SavesPath("g033/set.jpg");
                JSONNode immediate = w.Bridge.T_CameraOp(a);
                Assert.True(VamMcpBridge.T_IsAsyncPending(immediate), immediate.ToString(""));
                Coro.RunToCompletion(w.Bridge.Stub_StartedCoroutines[0]);
                JSONNode c = w.Bridge.LastReply["content"];
                Assert.True(c["captured"].AsBool, w.Bridge.LastReply.ToString(""));
                Assert.Equal(0.945f, c["angles"][0]["lookAt"]["y"].AsFloat, 3);
                Assert.Equal(11, c["angles"][1]["totalKeyPoints"].AsInt);
                Assert.Equal("Girl", c["subject"].Value);
            }
        }

        [Fact]
        public void Orbit_turns_with_facing_subject()
        {
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                StagePerson(w, "Girl", 1f);
                var a = new JSONClass();
                a["mode"] = "orbit";
                a["subject"] = "Girl";
                a["distance"].AsFloat = 3f;
                a["facing"] = "subject";
                JSONNode c = Ok(w, a);
                Assert.Equal(180f, c["facingYaw"].AsFloat, 3);
                Assert.Equal(-3f, c["placed"]["z"].AsFloat, 2);
            }
        }

        [Fact]
        public void AutoSearch_refits_the_subject_at_the_yaw_it_picks()
        {
            using (var w = new VamWorld())
            {
                Camera cam = w.StageCameraRig();
                // Every angle sees nothing (viewport behind the camera), so the search sweeps all
                // and keeps the seed; its report must still be the subject fit at that yaw.
                cam.Stub_ViewportPoint = new Vector3(0.5f, 0.5f, -1f);
                StagePerson(w, "Girl", 1f);
                JSONClass a = Thumb("Girl", 0.58f);
                a["autoSearch"] = "true";
                JSONNode c = Ok(w, a);
                Assert.True(c["autoSearched"].AsBool, c.ToString(""));
                Assert.Equal((0.8018f + 1.84f) / 2f, c["lookAt"]["y"].AsFloat, 3);
                Assert.Equal(4, c["croppedParts"].AsInt);
                Assert.Equal(7, c["totalKeyPoints"].AsInt);
            }
        }

        [Fact]
        public void AutoSearch_reports_the_fit_of_the_winning_yaw()
        {
            using (var w = new VamWorld())
            {
                Camera cam = w.StageCameraRig();
                cam.fieldOfView = 60f;
                Transform rig = w.Controller.navigationRig;
                rig.Stub_OnPositionSet = v =>
                {
                    cam.transform.position = cam.transform.position + (v - rig.position);
                    return v;
                };
                // Wide shoulders: the fit is wider seen from the front than from the side.
                Atom girl = StagePerson(w, "Girl", 1f);
                foreach (Rigidbody rb in girl.linkableRigidbodies)
                {
                    if (rb.name == "lShldr") rb.position = new Vector3(1.2f, 1.4f, 0f);
                    if (rb.name == "rShldr") rb.position = new Vector3(-1.2f, 1.4f, 0f);
                }
                int calls = 0;
                cam.Stub_ViewportPointFor = p =>
                {
                    // In frame only once the camera has moved off the front (the search's 2nd try).
                    calls++;
                    return cam.transform.position.x > 0.5f ? new Vector3(0.5f, 0.5f, 3f)
                                                           : new Vector3(0.5f, 0.5f, -1f);
                };
                JSONClass a = Frame("Girl");
                a["autoSearch"] = "true";
                JSONNode c = Ok(w, a);
                Assert.True(calls > 0);
                Assert.True(c["autoSearched"].AsBool, c.ToString(""));
                Assert.Equal(30f, c["yaw"].AsFloat, 3);
                // At yaw 30 the shoulders span 2.4 x cos(30) = 2.078 across the view: half 1.039.
                Assert.Equal(1.039f * 1.25f / Mathf.Tan(30f * Mathf.Deg2Rad), c["fitDistance"].AsFloat, 2);
            }
        }

        [Fact]
        public void Subject_on_reset_is_refused()
        {
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                var a = new JSONClass();
                a["mode"] = "reset";
                a["subject"] = "Girl";
                Refused(w, a, "bad_request");
            }
        }

        [Fact]
        public void The_bodyPart_refusal_says_handle_and_inactive_bodies_are_not_framed()
        {
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                StagePerson(w, "Girl", 1f);
                JSONClass a = Frame("Girl");
                a["bodyPart"] = "lHandControl";
                string e = Refused(w, a, "not_found")["error"].Value;
                Assert.Contains("control", e);
                Assert.Contains("inactive", e);
            }
        }

        [Fact]
        public void A_lying_body_falls_back_to_world_facing()
        {
            // Supine: the shoulder line is level, so it would read a "front" along head-feet.
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                var atom = new Atom { uid = "Lying", type = "Person" };
                atom.linkableRigidbodies = new[]
                {
                    Rb("head", 0f, 0.3f, 0.7f), Rb("neck", 0f, 0.3f, 0.6f), Rb("hip", 0f, 0.3f, 0f),
                    Rb("lShldr", 0.2f, 0.3f, 0.5f), Rb("rShldr", -0.2f, 0.3f, 0.5f),
                };
                w.Controller.Stub_Atoms["Lying"] = atom;
                JSONClass a = Frame("Lying");
                a["facing"] = "subject";
                JSONNode c = Ok(w, a);
                Assert.True(c["facingFallback"].AsBool, c.ToString(""));
                Assert.Equal(0f, c["facingYaw"].AsFloat, 3);
            }
        }

        [Fact]
        public void A_search_whose_final_placement_fails_says_where_the_camera_was_left()
        {
            // Re-review minor 3: returning the seed while the camera sits at the last candidate
            // would describe a pose the camera is not in.
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                var seed = new JSONClass();
                seed["ok"].AsBool = true;
                seed["visibleKeyPoints"].AsInt = 0;
                int calls = 0;
                JSONClass r = w.Bridge.T_AutoSearchYaw(0f, seed, y =>
                {
                    calls++;
                    var rep = new JSONClass();
                    // Every candidate places but sees nothing; the re-placement (call 12) fails.
                    rep["ok"].AsBool = calls <= 11;
                    rep["visibleKeyPoints"].AsInt = 0;
                    return rep;
                });
                Assert.Equal(12, calls);
                Assert.True(r["searchFinalPlacementFailed"].AsBool, r.ToString(""));
                Assert.Equal(180f, r["cameraLeftAtYaw"].AsFloat, 3);
            }
        }

        static Atom Leaning(VamWorld w, string uid, float degreesAboveLevel)
        {
            var atom = new Atom { uid = uid, type = "Person" };
            float c = Mathf.Cos(degreesAboveLevel * Mathf.Deg2Rad);
            float sn = Mathf.Sin(degreesAboveLevel * Mathf.Deg2Rad);
            atom.linkableRigidbodies = new[]
            {
                Rb("hip", 0f, 1f, 0f), Rb("neck", 0f, 1f + 0.5f * sn, 0.5f * c),
                Rb("head", 0f, 1.1f + 0.5f * sn, 0.5f * c),
                Rb("lShldr", 0.2f, 1f + 0.45f * sn, 0.45f * c),
                Rb("rShldr", -0.2f, 1f + 0.45f * sn, 0.45f * c),
            };
            w.Controller.Stub_Atoms[uid] = atom;
            return atom;
        }

        [Theory]
        [InlineData(50f, false)]   // more vertical than horizontal: the shoulders give the front
        [InlineData(40f, true)]    // more horizontal than vertical: no front for a yaw
        public void Facing_falls_back_once_the_spine_is_more_horizontal_than_vertical(float deg,
                                                                                      bool fallback)
        {
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                Leaning(w, "Lean", deg);
                JSONClass a = Frame("Lean");
                a["facing"] = "subject";
                JSONNode r = Ok(w, a);
                Assert.Equal(fallback, r["facingFallback"].AsBool);
            }
        }

        [Fact]
        public void A_chooser_without_subject_or_keyPoints_is_refused_as_needing_a_subject()
        {
            // Sweep survivor: with keyPoints the "drop keyPoints" refusal hid this one.
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                var a = new JSONClass();
                a["mode"] = "frame";
                a["lookAt"] = P(0f, 1f, 0f);
                a["shot"] = "face";
                Assert.Contains("pass 'subject'", Refused(w, a, "bad_request")["error"].Value);
            }
        }
    }
}
