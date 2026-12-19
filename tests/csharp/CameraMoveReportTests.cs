// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// What a camera move reports beside its placement (in frame or not, dropped subjects, a failed
// search, lead room, a hidden UI), its straight-down look, and the cap on a view-set's angles.
using SimpleJSON;
using UnityEngine;
using Xunit;

namespace VamMcp.Tests
{
    public class CameraMoveReportTests
    {
        static JSONNode Ok(VamWorld w, JSONClass args)
        {
            JSONNode r = w.Bridge.T_CameraOp(args);
            Assert.True(r["ok"].AsBool, r.ToString(""));
            return r["content"];
        }

        static JSONClass PlaceSeeing(float u, float v)
        {
            var a = new JSONClass();
            a["mode"] = "place";
            a["position"] = CameraSubjectTests.P(0f, 1f, 2f);
            a["lookAt"] = CameraSubjectTests.P(0f, 1f, 0f);
            var keys = new JSONArray();
            keys.Add(CameraSubjectTests.P(0f, 1f, 0f));
            a["keyPoints"] = keys;
            return a;
        }

        // A point counts as in frame only 0.03 inside every edge: at 0.98 the scalp can be cut off.
        [Theory]
        [InlineData(0.98f, 0.5f, false)]
        [InlineData(0.5f, 0.985f, false)]
        [InlineData(0.02f, 0.5f, false)]
        [InlineData(0.96f, 0.96f, true)]
        [InlineData(0.04f, 0.04f, true)]
        public void In_frame_keeps_a_margin_from_the_edge(float u, float v, bool inFrame)
        {
            using (var w = new VamWorld())
            {
                Camera cam = w.StageCameraRig();
                cam.Stub_ViewportPoint = new Vector3(u, v, 2f);
                JSONNode row = Ok(w, PlaceSeeing(u, v))["keyPoints"][0];
                Assert.Equal(inFrame, row["inFrame"].AsBool);
            }
        }

        // A straight-down look built with world up is degenerate (LookRotation gimbal lock).
        [Fact]
        public void A_camera_straight_above_its_aim_gets_a_finite_downward_rotation()
        {
            using (var w = new VamWorld())
            {
                Camera cam = w.StageCameraRig();
                var a = new JSONClass();
                a["mode"] = "place";
                a["position"] = CameraSubjectTests.P(0f, 3f, 0f);
                a["lookAt"] = CameraSubjectTests.P(0f, 1f, 0f);
                Ok(w, a);
                Vector3 f = Quaternion.Stub_LastLookForward.normalized;
                Vector3 up = Quaternion.Stub_LastLookUp.normalized;
                Assert.True(f.y < -0.99f, "looks straight down");
                Assert.True(Mathf.Abs(Vector3.Dot(f, up)) < 0.5f, "up hint parallel to the view");
            }
        }

        // An unresolved extra subject is said, never dropped silently.
        [Fact]
        public void An_unknown_subjects_uid_is_reported_as_dropped()
        {
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                JSONClass a = PlaceSeeing(0.5f, 0.5f);
                var subj = new JSONArray();
                subj.Add(new JSONData("Nope"));
                a["subjects"] = subj;
                JSONNode c = Ok(w, a);
                Assert.Equal("Nope", c["droppedTargets"][0].Value);
            }
        }

        // A yaw sweep cannot clear an overhead blocker; the failed search says what to try.
        [Fact]
        public void A_failed_view_set_search_says_to_change_pitch_or_distance()
        {
            using (var w = new VamWorld())
            {
                Camera cam = w.StageCameraRig();
                cam.Stub_ViewportPoint = new Vector3(0.5f, 0.5f, -1f);
                JSONClass a = CameraViewSetAnglesTests.KeyViewSet("top");
                a["autoSearch"] = "true";
                JSONNode row = Ok(w, a)["angles"][0];
                Assert.False(row["searchSucceeded"].AsBool);
                Assert.Contains("pitch", row["searchHint"].Value);
            }
        }

        // The angle count bounds the call's time, so a view-set that captures nothing has it too.
        [Fact]
        public void More_than_24_angles_are_refused()
        {
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                var names = new string[25];
                for (int i = 0; i < names.Length; i++) names[i] = "front";
                JSONNode r = w.Bridge.T_CameraOp(CameraViewSetAnglesTests.KeyViewSet(names));
                Assert.False(r["ok"].AsBool);
                Assert.Equal("bad_request", r["category"].Value);
                Assert.Contains("24", r["error"].Value);
            }
        }

        // Lead room only when facing is known.
        [Fact]
        public void A_facing_fallback_gives_the_eyeline_but_no_lead_room()
        {
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                var atom = new Atom { uid = "Bust", type = "Person" };
                atom.linkableRigidbodies = new[]
                {
                    CameraSubjectTests.Rb("head", 0f, 1.6f, 0f), CameraSubjectTests.Rb("neck", 0f, 1.5f, 0f),
                    CameraSubjectTests.Rb("chest", 0f, 1.35f, 0f),
                };
                w.Controller.Stub_Atoms["Bust"] = atom;
                JSONClass a = CameraSubjectTests.Frame("Bust");
                a["thirds"] = "true";
                a["facing"] = "subject";
                a["yaw"].AsFloat = 90f;
                JSONNode c = Ok(w, a);
                Assert.True(c["facingFallback"].AsBool);
                Assert.True(c["thirdsApplied"].AsBool);
                Assert.False(c["leadRoom"].AsBool);
            }
        }

        // A clean capture hides only VaM's own UI; the reply says whether it was hidden.
        [Fact]
        public void A_move_capture_reports_whether_the_ui_was_hidden()
        {
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                JSONClass a = PlaceSeeing(0.5f, 0.5f);
                a["path"] = w.SavesPath("l/c.jpg");
                a["includeUi"] = "false";
                JSONNode immediate = w.Bridge.T_CameraOp(a);
                Assert.True(VamMcpBridge.T_IsAsyncPending(immediate));
                Coro.RunToCompletion(w.Bridge.Stub_StartedCoroutines[0]);
                JSONNode c = w.Bridge.LastReply["content"];
                Assert.True(c["uiHidden"] is JSONData, c.ToString(""));
            }
        }

    }
}
