// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// G-033 part 2, F1: view-set angle names `high` / `top` / `low` and numeric "yaw" / "yaw/pitch"
// (spec docs/superpowers/specs/2026-11-27-camera-framing-design.md, "Part 2 rulings"). The reference
// engine (vamctl live-view-set) took both; without them a top-down or a 45-degree three-quarter was
// unreachable from one view-set call, and the dock check needed three separate placements.
using System.IO;
using SimpleJSON;
using UnityEngine;
using Xunit;

namespace VamMcp.Tests
{
    public class CameraViewSetAnglesTests
    {
        static JSONClass P(float x, float y, float z) { return CameraSubjectTests.P(x, y, z); }

        internal static JSONClass KeyViewSet(params string[] angles)
        {
            var a = new JSONClass();
            a["mode"] = "view-set";
            var keys = new JSONArray();
            keys.Add(P(0f, 0.2f, 0f));
            keys.Add(P(0f, 1.8f, 0f));
            a["keyPoints"] = keys;
            var arr = new JSONArray();
            foreach (string n in angles) arr.Add(new JSONData(n));
            a["angles"] = arr;
            return a;
        }

        static JSONNode Ok(VamWorld w, JSONClass args)
        {
            JSONNode r = w.Bridge.T_CameraOp(args);
            Assert.True(r["ok"].AsBool, r.ToString(""));
            return r["content"];
        }

        [Theory]
        [InlineData("high", 0f, 22f)]
        [InlineData("top", 0f, 72f)]
        [InlineData("low", 0f, -15f)]
        public void A_named_height_sets_its_own_pitch_over_the_calls(string name, float yaw, float pitch)
        {
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                JSONClass a = KeyViewSet(name);
                a["pitch"].AsFloat = 5f;   // overridden by the name's own pitch
                JSONNode row = Ok(w, a)["angles"][0];
                Assert.Equal("", row["error"].Value);
                Assert.Equal(yaw, row["yaw"].AsFloat, 3);
                Assert.Equal(pitch, row["pitch"].AsFloat, 3);
            }
        }

        [Fact]
        public void High_raises_the_camera_and_low_lowers_it()
        {
            // The reference's latent pitch-sign bug: +pitch once LOWERED the camera.
            using (var w = new VamWorld())
            {
                Camera cam = w.StageCameraRig();
                Transform rig = w.Controller.navigationRig;
                rig.Stub_OnPositionSet = v =>
                {
                    cam.transform.position = cam.transform.position + (v - rig.position);
                    return v;
                };
                Ok(w, KeyViewSet("high"));
                Assert.True(cam.transform.position.y > 1f, "high: " + cam.transform.position.y);
                Ok(w, KeyViewSet("low"));
                Assert.True(cam.transform.position.y < 1f, "low: " + cam.transform.position.y);
            }
        }

        [Fact]
        public void A_compass_name_keeps_the_calls_pitch()
        {
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                JSONClass a = KeyViewSet("back");
                a["pitch"].AsFloat = 5f;
                JSONNode row = Ok(w, a)["angles"][0];
                Assert.Equal(180f, row["yaw"].AsFloat, 3);
                Assert.Equal(5f, row["pitch"].AsFloat, 3);
            }
        }

        [Fact]
        public void Yaw_slash_pitch_places_at_both_numbers()
        {
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                JSONClass a = KeyViewSet("45/10", "-30.5/-12");
                a["pitch"].AsFloat = 5f;
                JSONNode c = Ok(w, a);
                Assert.Equal(45f, c["angles"][0]["yaw"].AsFloat, 3);
                Assert.Equal(10f, c["angles"][0]["pitch"].AsFloat, 3);
                Assert.Equal(-30.5f, c["angles"][1]["yaw"].AsFloat, 3);
                Assert.Equal(-12f, c["angles"][1]["pitch"].AsFloat, 3);
                // Placed there: the camera sits above the aim at +10 degrees.
                Assert.Equal("", c["angles"][0]["error"].Value);
            }
        }

        [Fact]
        public void A_bare_yaw_number_keeps_the_calls_pitch()
        {
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                JSONClass a = KeyViewSet("45");
                a["pitch"].AsFloat = 5f;
                JSONNode row = Ok(w, a)["angles"][0];
                Assert.Equal(45f, row["yaw"].AsFloat, 3);
                Assert.Equal(5f, row["pitch"].AsFloat, 3);
            }
        }

        [Theory]
        [InlineData("abc")]
        [InlineData("45/x")]
        [InlineData("1/2/3")]
        [InlineData("NaN")]
        [InlineData("Infinity/0")]
        [InlineData("/10")]
        [InlineData("")]
        public void Anything_unparseable_stays_an_unknown_angle_row(string name)
        {
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                JSONNode c = Ok(w, KeyViewSet(name, "front"));
                Assert.Equal("unknown angle name", c["angles"][0]["error"].Value);
                Assert.Equal("", c["angles"][1]["error"].Value);
            }
        }

        [Theory]
        [InlineData("0/90")]
        [InlineData("0/-89.5")]
        public void A_numeric_pitch_at_the_pole_is_a_row_error(string name)
        {
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                JSONNode row = Ok(w, KeyViewSet(name))["angles"][0];
                Assert.Equal("angle pitch must be within -89 and 89", row["error"].Value);
            }
        }

        [Fact]
        public void Pitch_89_is_accepted()
        {
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                JSONNode row = Ok(w, KeyViewSet("0/89", "0/-89"))["angles"][0];
                Assert.Equal("", row["error"].Value);
                Assert.Equal(89f, row["pitch"].AsFloat, 3);
            }
        }

        [Fact]
        public void Facing_subject_turns_named_heights_and_numbers_to_her_front()
        {
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                CameraSubjectTests.StagePerson(w, "Girl", 1f);   // faces world -Z: front yaw 180
                JSONClass a = CameraSubjectTests.ViewSet("Girl", "high", "45/10");
                a["facing"] = "subject";
                JSONNode c = Ok(w, a);
                Assert.Equal(180f, c["angles"][0]["yaw"].AsFloat, 3);
                Assert.Equal(22f, c["angles"][0]["pitch"].AsFloat, 3);
                Assert.Equal(225f, c["angles"][1]["yaw"].AsFloat, 3);
                Assert.Equal(10f, c["angles"][1]["pitch"].AsFloat, 3);
            }
        }

        [Fact]
        public void A_captured_numeric_angle_has_no_slash_in_its_file_name()
        {
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                JSONClass a = KeyViewSet("45/10", "top");
                a["path"] = w.SavesPath("n/set.jpg");
                JSONNode immediate = w.Bridge.T_CameraOp(a);
                Assert.True(VamMcpBridge.T_IsAsyncPending(immediate), immediate.ToString(""));
                Coro.RunToCompletion(w.Bridge.Stub_StartedCoroutines[0]);
                JSONNode c = w.Bridge.LastReply["content"];
                Assert.True(c["captured"].AsBool, w.Bridge.LastReply.ToString(""));
                Assert.True(File.Exists(w.SavesPath("n/set_45_10.jpg")));
                Assert.True(File.Exists(w.SavesPath("n/set_top.jpg")));
                Assert.EndsWith("n/set_45_10.jpg", c["angles"][0]["image"].Value);
                Assert.False(Directory.Exists(w.SavesPath("n/set_45")));
            }
        }

        [Fact]
        public void An_unparseable_angle_is_not_captured_or_counted()
        {
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                JSONClass a = KeyViewSet("0/90", "front");
                a["path"] = w.SavesPath("m/set.jpg");
                JSONNode immediate = w.Bridge.T_CameraOp(a);
                Assert.True(VamMcpBridge.T_IsAsyncPending(immediate), immediate.ToString(""));
                Coro.RunToCompletion(w.Bridge.Stub_StartedCoroutines[0]);
                JSONNode c = w.Bridge.LastReply["content"];
                Assert.Equal("", c["angles"][0]["image"].Value);
                Assert.Equal(c["frameW"].AsInt, c["w"].AsInt);   // one frame in the strip
            }
        }
    }
}
