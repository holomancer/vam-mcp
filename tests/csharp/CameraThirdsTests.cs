// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// G-033 F6: rule of thirds on a subject frame / view-set. The design said "aim 0.34 x half-height below
// the box centre", which at margin 1.25 pushes the headroom point (the box top, at 0.8 of the half)
// out of the frame -- cropping the crown the shot had just added. Ruled instead: the HEAD sits on the
// upper third line, and the fit grows when needed so the headroom point stays inside the margin.
using SimpleJSON;
using UnityEngine;
using Xunit;

namespace VamMcp.Tests
{
    public class CameraThirdsTests
    {
        static readonly float Tan30 = Mathf.Tan(30f * Mathf.Deg2Rad);   // the stub camera's fov is 60

        static JSONNode Ok(VamWorld w, JSONClass args)
        {
            JSONNode r = w.Bridge.T_CameraOp(args);
            Assert.True(r["ok"].AsBool, r.ToString(""));
            return r["content"];
        }

        static JSONNode Refused(VamWorld w, JSONClass args)
        {
            JSONNode r = w.Bridge.T_CameraOp(args);
            Assert.False(r["ok"].AsBool, r.ToString(""));
            Assert.Equal("bad_request", r["category"].Value);
            Assert.Contains("thirds", r["error"].Value);
            return r;
        }

        static JSONClass Thirds(string shot)
        {
            JSONClass a = CameraSubjectTests.Frame("Girl");
            a["shot"] = shot;
            a["thirds"] = "true";
            return a;
        }

        [Fact]
        public void The_head_sits_on_the_upper_third_line()
        {
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                CameraSubjectTests.StagePerson(w, "Girl", 1f);
                JSONNode c = Ok(w, Thirds("full"));
                Assert.True(c["thirdsApplied"].AsBool);
                float half = c["fitDistance"].AsFloat * Tan30;
                float aim = c["lookAt"]["y"].AsFloat;
                // Viewport v of the head = 0.5 + (head - aim) / (2 half) = 2/3.
                Assert.Equal(2f / 3f, 0.5f + (1.6f - aim) / (2f * half), 3);
                // The headroom point stays inside the frame.
                Assert.True((1.84f - aim) / half <= 0.8f + 1e-3f);
            }
        }

        [Fact]
        public void Parts_the_shift_pushes_below_the_frame_are_not_scored()
        {
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                CameraSubjectTests.StagePerson(w, "Girl", 1f);
                JSONNode c = Ok(w, Thirds("full"));
                Assert.Equal(2, c["croppedParts"].AsInt);   // both feet
                JSONNode rows = c["keyPoints"];
                for (int i = 0; i < rows.Count; i++)
                    Assert.NotEqual("lFoot", rows[i]["part"].Value);
            }
        }

        [Fact]
        public void A_face_shot_grows_so_the_crown_stays_in_frame()
        {
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                CameraSubjectTests.StagePerson(w, "Girl", 1f);
                JSONNode c = Ok(w, Thirds("face"));
                float half = c["fitDistance"].AsFloat * Tan30;
                // (crown - head) / (1/margin - 1/3) = 0.18 / (0.8 - 1/3).
                Assert.Equal(0.18f / (0.8f - 1f / 3f), half, 3);
                float aim = c["lookAt"]["y"].AsFloat;
                Assert.Equal(1.6f - half / 3f, aim, 3);
                Assert.Equal(0.8f, (1.78f - aim) / half, 3);
            }
        }

        [Fact]
        public void Lead_room_opens_toward_the_side_she_faces()
        {
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                CameraSubjectTests.StagePerson(w, "Girl", 1f);   // faces world -Z
                JSONClass a = Thirds("chest");
                a["facing"] = "subject";
                a["yaw"].AsFloat = 90f;   // a profile: her front runs across the view
                JSONNode c = Ok(w, a);
                Assert.True(c["leadRoom"].AsBool, c.ToString(""));
                // The aim moves toward where she faces (-Z), so she sits on the far third.
                Assert.True(c["lookAt"]["z"].AsFloat < -0.05f, c["lookAt"].ToString(""));
            }
        }

        [Fact]
        public void Front_on_there_is_no_lead_room()
        {
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                CameraSubjectTests.StagePerson(w, "Girl", 1f);
                JSONClass a = Thirds("chest");
                a["facing"] = "subject";
                JSONNode c = Ok(w, a);
                Assert.False(c["leadRoom"].AsBool);
                Assert.Equal(0f, c["lookAt"]["x"].AsFloat, 3);
            }
        }

        [Fact]
        public void World_facing_gives_no_lead_room()
        {
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                CameraSubjectTests.StagePerson(w, "Girl", 1f);
                JSONClass a = Thirds("chest");
                a["yaw"].AsFloat = 90f;
                Assert.False(Ok(w, a)["leadRoom"].AsBool);
            }
        }

        [Fact]
        public void A_view_set_composes_each_angle()
        {
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                CameraSubjectTests.StagePerson(w, "Girl", 1f);
                JSONClass a = CameraSubjectTests.ViewSet("Girl", "front", "right");
                a["shot"] = "face";
                a["thirds"] = "true";
                JSONNode c = Ok(w, a);
                Assert.True(c["thirdsApplied"].AsBool);
                for (int i = 0; i < 2; i++)
                {
                    float half = c["angles"][i]["fitDistance"].AsFloat * Tan30;
                    Assert.Equal(1.6f - half / 3f, c["angles"][i]["lookAt"]["y"].AsFloat, 3);
                }
            }
        }

        [Fact]
        public void Thirds_needs_a_single_subject_shot_with_a_head_on_frame_or_view_set()
        {
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                CameraSubjectTests.StagePerson(w, "Girl", 1f);
                CameraSubjectTests.StagePerson(w, "Guy", 1f);
                var cube = new Atom { uid = "Cube", type = "Cube" };
                cube.linkableRigidbodies = new[] { CameraSubjectTests.Rb("object", 2f, 0.5f, 0f) };
                w.Controller.Stub_Atoms["Cube"] = cube;

                var noSubject = new JSONClass();
                noSubject["mode"] = "frame";
                noSubject["thirds"] = "true";
                var keys = new JSONArray();
                keys.Add(CameraSubjectTests.P(0f, 1f, 0f));
                noSubject["keyPoints"] = keys;
                Refused(w, noSubject);

                JSONClass orbit = Thirds("full");
                orbit["mode"] = "orbit";
                Refused(w, orbit);

                JSONClass part = CameraSubjectTests.Frame("Girl");
                part["bodyPart"] = "head";
                part["thirds"] = "true";
                Refused(w, part);

                JSONClass look = Thirds("full");
                look["lookAt"] = CameraSubjectTests.P(0f, 1f, 0f);
                Refused(w, look);

                var group = new JSONClass();
                group["mode"] = "frame";
                group["shot"] = "full";
                group["thirds"] = "true";
                var both = new JSONArray();
                both.Add(new JSONData("Girl"));
                both.Add(new JSONData("Guy"));
                group["subjects"] = both;
                Refused(w, group);

                JSONClass prop = CameraSubjectTests.Frame("Cube");
                prop["thirds"] = "true";
                Refused(w, prop);
            }
        }

        [Fact]
        public void Without_thirds_nothing_is_reported()
        {
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                CameraSubjectTests.StagePerson(w, "Girl", 1f);
                JSONNode c = Ok(w, CameraSubjectTests.Frame("Girl"));
                Assert.False(c["thirdsApplied"] is JSONData);
            }
        }
    }
}
