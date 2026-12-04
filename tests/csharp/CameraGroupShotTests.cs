// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// G-033 part 2, F5: `shot` with no `subject` frames every atom in `subjects` together -- the union of
// their shot parts, each head with its own headroom point (the reference engine's `--also`, proven live
// on 2- and 3-person scenes). `subjects` keeps its meaning: the atoms the shot is of, never occluders.
using System.Collections.Generic;
using SimpleJSON;
using UnityEngine;
using Xunit;

namespace VamMcp.Tests
{
    public class CameraGroupShotTests
    {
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

        static List<string> Parts(JSONNode c)
        {
            var names = new List<string>();
            JSONNode rows = c["keyPoints"];
            for (int i = 0; i < rows.Count; i++) names.Add(rows[i]["part"].Value);
            return names;
        }

        // Two people side by side: Girl at the origin, Guy 1.5 m along +X at 1.2x.
        static void StageCouple(VamWorld w)
        {
            CameraSubjectTests.StagePerson(w, "Girl", 1f);
            Atom guy = CameraSubjectTests.StagePerson(w, "Guy", 1.2f);
            foreach (Rigidbody rb in guy.linkableRigidbodies)
                rb.position = new Vector3(rb.position.x + 1.5f, rb.position.y * 1.2f, rb.position.z);
        }

        static JSONClass Group(string mode, string shot, params string[] uids)
        {
            var a = new JSONClass();
            a["mode"] = mode;
            a["shot"] = shot;
            var arr = new JSONArray();
            foreach (string u in uids) arr.Add(new JSONData(u));
            a["subjects"] = arr;
            return a;
        }

        [Fact]
        public void A_group_frame_takes_every_subjects_parts_each_with_its_headroom()
        {
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                StageCouple(w);
                JSONNode c = Ok(w, Group("frame", "face", "Girl", "Guy"));
                Assert.Equal(new List<string> { "Girl:head", "Girl:neck", "Girl:headroom",
                                                "Guy:head", "Guy:neck", "Guy:headroom" }, Parts(c));
                Assert.Equal("Girl", c["framedSubjects"][0].Value);
                Assert.Equal("Guy", c["framedSubjects"][1].Value);
                Assert.False(c["subject"] is JSONData, "a group has no one subject");
                Assert.Equal("subjectShot", c["lookAtSource"].Value);
                // The larger subject sets the reported scale and headroom (0.18 x 1.2).
                Assert.Equal(1.2f, c["subjectScale"].AsFloat, 4);
                Assert.Equal(0.216f, c["headroomM"].AsFloat, 4);
                // Centred between them: Girl's head x 0, Guy's 1.5.
                Assert.Equal(0.75f, c["lookAt"]["x"].AsFloat, 3);
            }
        }

        [Fact]
        public void A_full_group_shot_frames_both_bodies()
        {
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                StageCouple(w);
                JSONNode c = Ok(w, Group("frame", "full", "Girl", "Guy"));
                List<string> parts = Parts(c);
                Assert.Contains("Girl:lFoot", parts);
                Assert.Contains("Guy:lFoot", parts);
                Assert.DoesNotContain("Guy:lHandControl", parts);
                Assert.Equal("Girl:head", c["shotParts"][0].Value);
            }
        }

        [Fact]
        public void A_group_view_set_fits_per_angle()
        {
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                StageCouple(w);
                JSONClass a = Group("view-set", "full", "Girl", "Guy");
                var angles = new JSONArray();
                angles.Add(new JSONData("front"));
                angles.Add(new JSONData("right"));
                a["angles"] = angles;
                JSONNode c = Ok(w, a);
                for (int i = 0; i < 2; i++)
                {
                    // Each angle aims at the pair's own box, both bodies scored.
                    Assert.Equal(0.75f, c["angles"][i]["lookAt"]["x"].AsFloat, 3);
                    Assert.Equal(22, c["angles"][i]["totalKeyPoints"].AsInt);
                }
                Assert.Equal("Guy", c["framedSubjects"][1].Value);
            }
        }

        [Fact]
        public void An_unknown_atom_in_a_group_is_not_found()
        {
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                StageCouple(w);
                JSONNode r = Refused(w, Group("frame", "full", "Girl", "Nobody"), "not_found");
                Assert.Contains("Nobody", r["error"].Value);
            }
        }

        [Fact]
        public void Facing_subject_on_a_group_is_refused_as_ambiguous()
        {
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                StageCouple(w);
                JSONClass a = Group("frame", "full", "Girl", "Guy");
                a["facing"] = "subject";
                JSONNode r = Refused(w, a, "bad_request");
                Assert.Contains("one", r["error"].Value);
            }
        }

        [Theory]
        [InlineData("controller", "headControl")]
        [InlineData("bodyPart", "head")]
        public void A_part_focus_needs_one_subject(string key, string value)
        {
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                StageCouple(w);
                JSONClass a = Group("frame", "full", "Girl", "Guy");
                a.Remove("shot");
                a[key] = value;
                Refused(w, a, "bad_request");
            }
        }

        [Fact]
        public void A_shot_with_neither_subject_nor_subjects_is_still_refused()
        {
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                var a = new JSONClass();
                a["mode"] = "frame";
                a["shot"] = "full";
                JSONNode r = Refused(w, a, "bad_request");
                Assert.Contains("subjects", r["error"].Value);
            }
        }

        [Fact]
        public void A_group_member_without_a_head_refuses_a_face_shot()
        {
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                CameraSubjectTests.StagePerson(w, "Girl", 1f);
                var cube = new Atom { uid = "Cube", type = "Cube" };
                cube.linkableRigidbodies = new[] { CameraSubjectTests.Rb("object", 2f, 0.5f, 0f) };
                w.Controller.Stub_Atoms["Cube"] = cube;
                JSONNode r = Refused(w, Group("frame", "face", "Girl", "Cube"), "bad_request");
                Assert.Contains("Cube", r["error"].Value);
            }
        }

        [Fact]
        public void A_group_topFrac_keeps_the_top_of_the_union()
        {
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                StageCouple(w);
                JSONClass a = Group("frame", "full", "Girl", "Guy");
                a["topFrac"].AsFloat = 0.5f;
                JSONNode c = Ok(w, a);
                Assert.True(c["croppedParts"].AsInt > 0, c.ToString(""));
                Assert.DoesNotContain("Girl:lFoot", Parts(c));
            }
        }
    }
}
