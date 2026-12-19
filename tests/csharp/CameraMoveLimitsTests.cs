// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// Limits of the camera's move arguments (thirds with a fixed distance, the margin range, a steep
// pitch), and a reset that lands while a move capture is hiding the UI.
using System.Collections;
using SimpleJSON;
using UnityEngine;
using Xunit;

namespace VamMcp.Tests
{
    public class CameraMoveLimitsTests
    {
        static JSONNode Refused(VamWorld w, JSONClass args, string words)
        {
            JSONNode r = w.Bridge.T_CameraOp(args);
            Assert.False(r["ok"].AsBool, r.ToString(""));
            Assert.Equal("bad_request", r["category"].Value);
            Assert.Contains(words, r["error"].Value);
            return r;
        }

        static JSONNode Ok(VamWorld w, JSONClass args)
        {
            JSONNode r = w.Bridge.T_CameraOp(args);
            Assert.True(r["ok"].AsBool, r.ToString(""));
            return r["content"];
        }

        // Thirds is solved for the fitted frame; a fixed distance renders another one.
        [Fact]
        public void Thirds_with_a_fixed_distance_is_refused()
        {
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                CameraSubjectTests.StagePerson(w, "Girl", 1f);
                JSONClass a = CameraSubjectTests.ViewSet("Girl", "front");
                a["thirds"] = "true";
                a["distance"].AsFloat = 3f;
                Refused(w, a, "thirds");
            }
        }

        // Below 1 / (1 - 2 x 0.03) the fit's edge points fall in the in-frame margin. Above 10, and
        // a margin that is no number, are refused too.
        [Theory]
        [InlineData("1")]
        [InlineData("1.05")]
        [InlineData("0")]
        [InlineData("abc")]
        [InlineData("11")]
        public void A_margin_outside_1_07_to_10_is_refused(string margin)
        {
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                CameraSubjectTests.StagePerson(w, "Girl", 1f);
                JSONClass a = CameraSubjectTests.Frame("Girl");
                a["margin"] = margin;
                Refused(w, a, "margin");
            }
        }

        [Fact]
        public void The_smallest_margin_is_accepted()
        {
            using (var w = new VamWorld())
            {
                Camera cam = w.StageCameraRig();
                CameraSubjectTests.StagePerson(w, "Girl", 1f);
                JSONClass a = CameraSubjectTests.Frame("Girl");
                a["margin"].AsFloat = 1.07f;
                Assert.True(Ok(w, a)["fitDistance"].AsFloat > 0f);
            }
        }

        [Theory]
        [InlineData("orbit")]
        [InlineData("place")]
        public void Margin_on_a_mode_without_a_fit_is_refused(string mode)
        {
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                CameraSubjectTests.StagePerson(w, "Girl", 1f);
                var a = new JSONClass();
                a["mode"] = mode;
                a["subject"] = "Girl";
                if (mode == "place") a["position"] = CameraSubjectTests.P(0f, 1f, 3f);
                a["margin"].AsFloat = 1.3f;
                Refused(w, a, "margin");
            }
        }

        // A steep but allowed pitch keeps world up, so the image agrees with the fit's basis.
        [Fact]
        public void Pitch_89_keeps_world_up()
        {
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                var a = new JSONClass();
                a["mode"] = "orbit";
                a["lookAt"] = CameraSubjectTests.P(0f, 1f, 0f);
                a["distance"].AsFloat = 0.4f;
                a["pitch"].AsFloat = 89f;
                Ok(w, a);
                Vector3 up = Quaternion.Stub_LastLookUp;
                Assert.Equal(1f, up.y, 4);
            }
        }

        // A reset that lands while the routine hides the UI stops it before it moves.
        [Fact]
        public void A_reset_during_the_ui_hide_stops_a_move_capture_before_it_moves()
        {
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                var a = new JSONClass();
                a["mode"] = "place";
                a["position"] = CameraSubjectTests.P(0f, 1f, 2f);
                a["lookAt"] = CameraSubjectTests.P(0f, 1f, 0f);
                a["path"] = w.SavesPath("r/early.jpg");
                a["includeUi"] = "false";
                JSONNode immediate = w.Bridge.T_CameraOp(a);
                Assert.True(VamMcpBridge.T_IsAsyncPending(immediate), immediate.ToString(""));
                IEnumerator co = w.Bridge.Stub_StartedCoroutines[0];
                Assert.True(co.MoveNext());   // hid the UI, yielded a frame
                var reset = new JSONClass();
                reset["mode"] = "reset";
                Assert.True(w.Bridge.T_CameraOp(reset)["content"]["deferred"].AsBool);
                Coro.RunToCompletion(co);
                Assert.False(w.Bridge.LastReply["ok"].AsBool);
                Assert.Equal(0f, w.Controller.navigationRig.position.z, 4);
            }
        }
    }
}
