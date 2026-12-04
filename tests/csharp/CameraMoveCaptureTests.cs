// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// G-033 part 2, F4: `path` on place / orbit / frame captures the placed view INSIDE the call, through
// the view-set capture lane with one row. Before, only a view-set could capture: a framed shot needed
// auto_reset=false + a screenshot, two calls with the user's view left moved in between.
using System.IO;
using SimpleJSON;
using UnityEngine;
using Xunit;

namespace VamMcp.Tests
{
    public class CameraMoveCaptureTests
    {
        static JSONClass Place(string path)
        {
            var a = new JSONClass();
            a["mode"] = "place";
            a["position"] = CameraSubjectTests.P(0f, 1f, 2f);
            a["lookAt"] = CameraSubjectTests.P(0f, 1f, 0f);
            var keys = new JSONArray();
            keys.Add(CameraSubjectTests.P(0f, 1f, 0f));
            a["keyPoints"] = keys;
            if (path != null) a["path"] = path;
            return a;
        }

        static JSONNode Run(VamWorld w, JSONClass args)
        {
            JSONNode immediate = w.Bridge.T_CameraOp(args);
            Assert.True(VamMcpBridge.T_IsAsyncPending(immediate), immediate.ToString(""));
            Coro.RunToCompletion(w.Bridge.Stub_StartedCoroutines[0]);
            return w.Bridge.LastReply;
        }

        [Fact]
        public void Place_with_a_path_writes_one_image_at_the_path_and_reports_the_move()
        {
            using (var w = new VamWorld())
            {
                Camera cam = w.StageCameraRig();
                cam.Stub_ViewportPoint = new Vector3(0.5f, 0.5f, 2f);
                JSONNode r = Run(w, Place(w.SavesPath("p/shot.jpg")));
                Assert.True(r["ok"].AsBool, r.ToString(""));
                JSONNode c = r["content"];
                Assert.True(c["captured"].AsBool);
                Assert.True(File.Exists(w.SavesPath("p/shot.jpg")));
                Assert.False(File.Exists(w.SavesPath("p/shot_place.jpg")), "no per-angle suffix");
                Assert.EndsWith("p/shot.jpg", c["image"].Value);
                Assert.True(c["w"].AsInt > 0 && c["h"].AsInt > 0);
                Assert.True(Supplied(c["frameNumber"]));
                Assert.True(Supplied(c["blankFrame"]));
                // The move's own report: what it placed and what it saw.
                Assert.Equal("place", c["mode"].Value);
                Assert.Equal(1, c["visibleKeyPoints"].AsInt);
                Assert.False(Supplied(c["strip"]));
            }
        }

        [Fact]
        public void The_capture_reads_the_frame_after_the_placement()
        {
            using (var w = new VamWorld())
            {
                Camera cam = w.StageCameraRig();
                Transform rig = w.Controller.navigationRig;
                rig.Stub_OnPositionSet = v =>
                {
                    cam.transform.position = cam.transform.position + (v - rig.position);
                    return v;
                };
                Vector3 at = new Vector3(float.NaN, 0f, 0f);
                Texture2D.Stub_OnReadPixels = () => { if (float.IsNaN(at.x)) at = cam.transform.position; };
                try
                {
                    JSONNode immediate = w.Bridge.T_CameraOp(Place(w.SavesPath("p/a.jpg")));
                    Assert.True(VamMcpBridge.T_IsAsyncPending(immediate));
                    // Nothing has moved yet: the move runs inside the capture lane.
                    Assert.Equal(0f, cam.transform.position.z, 4);
                    // The routine places, then waits for the END of that frame before it reads:
                    // a backbuffer read mid-frame is not the frame the placement rendered.
                    System.Collections.IEnumerator co = w.Bridge.Stub_StartedCoroutines[0];
                    Assert.True(co.MoveNext());
                    Assert.IsType<WaitForEndOfFrame>(co.Current);
                    Assert.True(float.IsNaN(at.x), "read before the end of the frame");
                    Coro.RunToCompletion(co);
                    Assert.Equal(2f, at.z, 3);
                    Assert.Equal(1f, at.y, 3);
                }
                finally { Texture2D.Stub_OnReadPixels = null; }
            }
        }

        [Fact]
        public void A_subject_frame_with_a_path_captures_the_framed_shot()
        {
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                CameraSubjectTests.StagePerson(w, "Girl", 1f);
                JSONClass a = CameraSubjectTests.Frame("Girl");
                a["path"] = w.SavesPath("p/girl.jpg");
                JSONNode r = Run(w, a);
                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.True(r["content"]["captured"].AsBool);
                Assert.Equal("Girl", r["content"]["subject"].Value);
                Assert.True(Supplied(r["content"]["fitDistance"]));
                Assert.True(File.Exists(w.SavesPath("p/girl.jpg")));
            }
        }

        [Fact]
        public void An_orbit_with_a_path_captures_too()
        {
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                var a = new JSONClass();
                a["mode"] = "orbit";
                a["lookAt"] = CameraSubjectTests.P(0f, 1f, 0f);
                a["distance"].AsFloat = 2f;
                a["path"] = w.SavesPath("p/orbit.png");
                JSONNode r = Run(w, a);
                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.True(File.Exists(w.SavesPath("p/orbit.png")));
            }
        }

        [Fact]
        public void A_busy_capture_lane_refuses_and_nothing_moves()
        {
            using (var w = new VamWorld())
            {
                Camera cam = w.StageCameraRig();
                w.Bridge.T_SetCaptureBusy(true);
                w.Bridge.T_BackdateCaptureBusy(-System.Environment.TickCount);   // claimed just now
                JSONNode r = w.Bridge.T_CameraOp(Place(w.SavesPath("p/b.jpg")));
                Assert.False(r["ok"].AsBool, r.ToString(""));
                Assert.Equal("queue_full", r["category"].Value);
                Assert.Equal(0f, w.Controller.navigationRig.position.z, 4);
                Assert.Empty(w.Bridge.Stub_StartedCoroutines);
            }
        }

        [Fact]
        public void A_path_outside_saves_is_refused_before_anything_moves()
        {
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                JSONNode r = w.Bridge.T_CameraOp(Place("../../evil.jpg"));
                Assert.False(r["ok"].AsBool);
                Assert.Equal("permission_denied", r["category"].Value);
                Assert.Empty(w.Bridge.Stub_StartedCoroutines);
            }
        }

        [Fact]
        public void A_move_the_lane_cannot_place_answers_with_its_refusal_and_frees_the_lane()
        {
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                JSONClass a = Place(w.SavesPath("p/n.jpg"));
                a["position"] = CameraSubjectTests.P(float.NaN, 0f, 0f);
                JSONNode r = w.Bridge.T_CameraOp(a);
                // A non-finite position is refused synchronously, before the lane is claimed.
                Assert.False(r["ok"].AsBool, r.ToString(""));
                Assert.False(w.Bridge.T_CaptureBusy);
            }
        }

        [Theory]
        [InlineData("get")]
        [InlineData("reset")]
        public void A_path_on_get_or_reset_is_refused(string mode)
        {
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                var a = new JSONClass();
                a["mode"] = mode;
                a["path"] = w.SavesPath("p/x.jpg");
                JSONNode r = w.Bridge.T_CameraOp(a);
                Assert.False(r["ok"].AsBool, r.ToString(""));
                Assert.Equal("bad_request", r["category"].Value);
            }
        }

        [Fact]
        public void A_reset_during_a_move_capture_stops_it_and_restores_the_view()
        {
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                JSONNode immediate = w.Bridge.T_CameraOp(Place(w.SavesPath("p/r.jpg")));
                Assert.True(VamMcpBridge.T_IsAsyncPending(immediate));
                var reset = new JSONClass();
                reset["mode"] = "reset";
                JSONNode deferred = w.Bridge.T_CameraOp(reset);
                Assert.True(deferred["content"]["deferred"].AsBool, deferred.ToString(""));
                Coro.RunToCompletion(w.Bridge.Stub_StartedCoroutines[0]);
                Assert.False(w.Bridge.LastReply["ok"].AsBool);
                Assert.False(File.Exists(w.SavesPath("p/r.jpg")));
                Assert.False(w.Bridge.T_CaptureBusy);
            }
        }

        static bool Supplied(JSONNode n) { return n is JSONClass || n is JSONArray || n is JSONData; }
    }
}
