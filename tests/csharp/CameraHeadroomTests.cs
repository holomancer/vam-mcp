// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// G-033 part 2, live finding L3 + the reference's "crown framing only on frame/portrait" lesson.
// Live 2026-11-27 (coordinator, Mia): a face shot with the fixed 0.24 m headroom put the hair top about
// 23% down the frame -- 0.24 m is more than the whole head. The headroom is a CROWN estimate; the
// margin already adds room proportional to the shot, so the headroom shrinks with the shot size.
using SimpleJSON;
using Xunit;

namespace VamMcp.Tests
{
    public class CameraHeadroomTests
    {
        static JSONNode Ok(VamWorld w, JSONClass args)
        {
            JSONNode r = w.Bridge.T_CameraOp(args);
            Assert.True(r["ok"].AsBool, r.ToString(""));
            return r["content"];
        }

        static JSONNode Row(JSONNode c, string part)
        {
            JSONNode rows = c["keyPoints"];
            for (int i = 0; i < rows.Count; i++)
                if (rows[i]["part"].Value == part) return rows[i];
            return null;
        }

        [Theory]
        [InlineData("full", 0.24f)]
        [InlineData("cowboy", 0.216f)]
        [InlineData("waist", 0.204f)]
        [InlineData("chest", 0.192f)]
        [InlineData("face", 0.18f)]
        public void Headroom_shrinks_with_the_shot_size(string shot, float metres)
        {
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                CameraSubjectTests.StagePerson(w, "Girl", 1f);
                JSONClass a = CameraSubjectTests.Frame("Girl");
                a["shot"] = shot;
                JSONNode c = Ok(w, a);
                Assert.Equal(metres, c["headroomM"].AsFloat, 4);
                Assert.Equal(1.6f + metres, Row(c, "headroom")["point"]["y"].AsFloat, 4);
            }
        }

        [Fact]
        public void The_shot_factor_scales_with_the_subject_too()
        {
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                CameraSubjectTests.StagePerson(w, "Giant", 4.5f);
                JSONClass a = CameraSubjectTests.Frame("Giant");
                a["shot"] = "face";
                Assert.Equal(0.81f, Ok(w, a)["headroomM"].AsFloat, 4);
            }
        }

        [Fact]
        public void A_face_shot_keeps_the_hair_near_the_top_edge()
        {
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                CameraSubjectTests.StagePerson(w, "Girl", 1f);
                JSONClass a = CameraSubjectTests.Frame("Girl");
                a["shot"] = "face";
                JSONNode c = Ok(w, a);
                // Box jaw-neck-crown: y 1.5 to 1.78, half 0.14 x 1.25 margin = 0.175; the frame top is
                // 1.64 + 0.175 = 1.815, so the crown (1.78) sits 0.035 / 0.35 = 10% down the frame.
                float aim = c["lookAt"]["y"].AsFloat;
                Assert.Equal(1.64f, aim, 3);
                float top = aim + 0.175f;
                Assert.InRange((top - 1.78f) / 0.35f, 0.09f, 0.11f);
            }
        }

        [Theory]
        [InlineData("orbit")]
        [InlineData("place")]
        public void Orbit_and_place_take_no_crown(string mode)
        {
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                CameraSubjectTests.StagePerson(w, "Girl", 1f);
                var a = new JSONClass();
                a["mode"] = mode;
                a["subject"] = "Girl";
                if (mode == "orbit") a["distance"].AsFloat = 3f;
                else a["position"] = CameraSubjectTests.P(0f, 1f, -3f);
                JSONNode c = Ok(w, a);
                Assert.Null(Row(c, "headroom"));
                Assert.Equal(0f, c["headroomM"].AsFloat, 4);
            }
        }
    }
}
