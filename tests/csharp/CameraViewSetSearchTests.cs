// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// G-033 part 2, F2 + F3: view-set `autoSearch` (per angle, with the angle's own placement) and a fixed
// `distance` per angle (the reference engine's fixed-distance orbit; the dock check's close-up).
using SimpleJSON;
using UnityEngine;
using Xunit;

namespace VamMcp.Tests
{
    public class CameraViewSetSearchTests
    {
        static JSONNode Ok(VamWorld w, JSONClass args)
        {
            JSONNode r = w.Bridge.T_CameraOp(args);
            Assert.True(r["ok"].AsBool, r.ToString(""));
            return r["content"];
        }

        static JSONNode Refused(VamWorld w, JSONClass args, string category, string words)
        {
            JSONNode r = w.Bridge.T_CameraOp(args);
            Assert.False(r["ok"].AsBool, r.ToString(""));
            Assert.Equal(category, r["category"].Value);
            Assert.Contains(words, r["error"].Value);
            return r;
        }

        // In VaM the camera rides the rig; the stub's transforms are independent, so follow it.
        static Camera FollowingRig(VamWorld w)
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

        [Fact]
        public void An_occluded_angle_is_searched_and_reports_the_winning_yaw()
        {
            using (var w = new VamWorld())
            {
                Camera cam = FollowingRig(w);
                // In frame only once the camera is off the front (+X side): the search's 2nd step.
                cam.Stub_ViewportPointFor = p => cam.transform.position.x > 0.5f
                    ? new Vector3(0.5f, 0.5f, 3f) : new Vector3(0.5f, 0.5f, -1f);
                JSONClass a = CameraViewSetAnglesTests.KeyViewSet("front");
                a["autoSearch"] = "true";
                JSONNode row = Ok(w, a)["angles"][0];
                Assert.True(row["autoSearched"].AsBool, row.ToString(""));
                Assert.True(row["searchSucceeded"].AsBool);
                Assert.Equal(30f, row["yaw"].AsFloat, 3);
                Assert.True(row["allVisible"].AsBool);
                // The camera is left at the winner (re-placed), so a capture reads that view.
                Assert.True(cam.transform.position.x > 0.5f);
            }
        }

        [Fact]
        public void A_clear_angle_is_not_searched()
        {
            using (var w = new VamWorld())
            {
                Camera cam = FollowingRig(w);
                cam.Stub_ViewportPoint = new Vector3(0.5f, 0.5f, 3f);
                JSONClass a = CameraViewSetAnglesTests.KeyViewSet("front");
                a["autoSearch"] = "true";
                JSONNode row = Ok(w, a)["angles"][0];
                Assert.False(Supplied(row["autoSearched"]), row.ToString(""));
                Assert.Equal(0f, row["yaw"].AsFloat, 3);
            }
        }

        [Fact]
        public void A_search_that_finds_nothing_keeps_the_angle_and_says_so()
        {
            using (var w = new VamWorld())
            {
                Camera cam = FollowingRig(w);
                cam.Stub_ViewportPoint = new Vector3(0.5f, 0.5f, -1f);
                JSONClass a = CameraViewSetAnglesTests.KeyViewSet("right");
                a["autoSearch"] = "true";
                JSONNode row = Ok(w, a)["angles"][0];
                Assert.True(row["autoSearched"].AsBool);
                Assert.False(row["searchSucceeded"].AsBool);
                Assert.Equal(90f, row["yaw"].AsFloat, 3);
            }
        }

        [Fact]
        public void A_subject_view_set_search_refits_at_the_winning_yaw()
        {
            using (var w = new VamWorld())
            {
                Camera cam = FollowingRig(w);
                cam.fieldOfView = 60f;
                Atom girl = CameraSubjectTests.StagePerson(w, "Girl", 1f);
                foreach (Rigidbody rb in girl.linkableRigidbodies)
                {
                    if (rb.name == "lShldr") rb.position = new Vector3(1.2f, 1.4f, 0f);
                    if (rb.name == "rShldr") rb.position = new Vector3(-1.2f, 1.4f, 0f);
                }
                cam.Stub_ViewportPointFor = p => cam.transform.position.x > 0.5f
                    ? new Vector3(0.5f, 0.5f, 3f) : new Vector3(0.5f, 0.5f, -1f);
                JSONClass a = CameraSubjectTests.ViewSet("Girl", "front");
                a["autoSearch"] = "true";
                JSONNode row = Ok(w, a)["angles"][0];
                Assert.True(row["searchSucceeded"].AsBool, row.ToString(""));
                Assert.Equal(30f, row["yaw"].AsFloat, 3);
                // At yaw 30 the shoulders span 2.4 x cos(30) across the view: half 1.039.
                Assert.Equal(1.039f * 1.25f / Mathf.Tan(30f * Mathf.Deg2Rad), row["fitDistance"].AsFloat, 2);
            }
        }

        [Fact]
        public void A_view_set_capture_reads_the_searched_view()
        {
            using (var w = new VamWorld())
            {
                Camera cam = FollowingRig(w);
                cam.Stub_ViewportPointFor = p => cam.transform.position.x > 0.5f
                    ? new Vector3(0.5f, 0.5f, 3f) : new Vector3(0.5f, 0.5f, -1f);
                JSONClass a = CameraViewSetAnglesTests.KeyViewSet("front");
                a["autoSearch"] = "true";
                a["path"] = w.SavesPath("s/set.jpg");
                JSONNode immediate = w.Bridge.T_CameraOp(a);
                Assert.True(VamMcpBridge.T_IsAsyncPending(immediate), immediate.ToString(""));
                float xAtCapture = float.NaN;
                Texture2D.Stub_OnReadPixels = () =>
                {
                    if (float.IsNaN(xAtCapture)) xAtCapture = cam.transform.position.x;
                };
                try
                {
                    Coro.RunToCompletion(w.Bridge.Stub_StartedCoroutines[0]);
                    JSONNode row = w.Bridge.LastReply["content"]["angles"][0];
                    Assert.Equal(30f, row["yaw"].AsFloat, 3);
                    Assert.True(xAtCapture > 0.5f, "captured at x " + xAtCapture);
                }
                finally { Texture2D.Stub_OnReadPixels = null; }
            }
        }

        [Fact]
        public void A_fixed_distance_places_every_angle_there()
        {
            using (var w = new VamWorld())
            {
                Camera cam = FollowingRig(w);
                JSONClass a = CameraViewSetAnglesTests.KeyViewSet("front", "right");
                a["distance"].AsFloat = 0.4f;
                JSONNode c = Ok(w, a);
                for (int i = 0; i < 2; i++)
                {
                    Assert.Equal(0.4f, c["angles"][i]["distance"].AsFloat, 4);
                    Assert.False(Supplied(c["angles"][i]["fitDistance"]));
                }
                // The last angle (right, yaw 90) is 0.4 m along +X from the aim (0, 1, 0).
                Assert.Equal(0.4f, cam.transform.position.x, 3);
                Assert.Equal(1f, cam.transform.position.y, 3);
                Assert.Equal(0.4f, c["distance"].AsFloat, 4);
            }
        }

        [Fact]
        public void A_fixed_distance_with_a_subject_still_aims_at_the_fitted_box()
        {
            using (var w = new VamWorld())
            {
                FollowingRig(w);
                CameraSubjectTests.StagePerson(w, "Girl", 1f);
                JSONClass a = CameraSubjectTests.ViewSet("Girl", "front");
                a["distance"].AsFloat = 5f;
                JSONNode row = Ok(w, a)["angles"][0];
                Assert.Equal(5f, row["distance"].AsFloat, 4);
                Assert.Equal(0.945f, row["lookAt"]["y"].AsFloat, 3);
                Assert.False(Supplied(row["fitDistance"]));
                // Placed there, not at the fit: 5 m in front of the fitted aim (sweep survivor).
                Assert.Equal(5f, w.Controller.MonitorCenterCamera.transform.position.z, 3);
            }
        }

        [Theory]
        [InlineData("0")]
        [InlineData("-1")]
        [InlineData("NaN")]
        [InlineData("abc")]
        [InlineData("1001")]
        public void A_distance_that_is_not_a_positive_number_is_refused(string d)
        {
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                JSONClass a = CameraViewSetAnglesTests.KeyViewSet("front");
                a["distance"] = d;
                Refused(w, a, "bad_request", "distance");
            }
        }

        [Fact]
        public void Distance_with_margin_is_refused_on_view_set()
        {
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                JSONClass a = CameraViewSetAnglesTests.KeyViewSet("front");
                a["distance"].AsFloat = 1f;
                a["margin"].AsFloat = 1.3f;
                Refused(w, a, "bad_request", "margin");
            }
        }

        [Fact]
        public void Distance_on_frame_is_refused()
        {
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                CameraSubjectTests.StagePerson(w, "Girl", 1f);
                JSONClass a = CameraSubjectTests.Frame("Girl");
                a["distance"].AsFloat = 2f;
                Refused(w, a, "bad_request", "FITS the distance");
            }
        }

        [Fact]
        public void AutoSearch_on_place_is_refused()
        {
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                var a = new JSONClass();
                a["mode"] = "place";
                a["position"] = CameraSubjectTests.P(0f, 1f, 2f);
                a["lookAt"] = CameraSubjectTests.P(0f, 1f, 0f);
                a["autoSearch"] = "true";
                Refused(w, a, "bad_request", "autoSearch");
            }
        }

        static bool Supplied(JSONNode n) { return n is JSONClass || n is JSONArray || n is JSONData; }
    }
}
