// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// `camera` sets the DESKTOP view's vertical field of view through VaM's own setting,
// SuperController.monitorCameraFOV.
//
// Why the setting and not Camera.fieldOfView: VaM re-applies the setting whenever its world UI
// (scene browser, wizard, Hub) closes, so a value written into the camera is undone; one written
// into the setting survives, and shows on VaM's own slider.
using System;
using SimpleJSON;
using UnityEngine;
using Xunit;

namespace VamMcp.Tests
{
    public class CameraFovTests
    {
        static JSONClass P(float x, float y, float z)
        {
            var p = new JSONClass();
            p["x"].AsFloat = x; p["y"].AsFloat = y; p["z"].AsFloat = z;
            return p;
        }

        // A rig the camera rides, at VaM's starting fov (40) -- the state a fresh desktop VaM is in.
        static Camera Stage(VamWorld w)
        {
            Camera cam = w.StageCameraRig();
            cam.fieldOfView = 40f;
            Transform rig = w.Controller.navigationRig;
            rig.Stub_OnPositionSet = v =>
            {
                cam.transform.position = cam.transform.position + (v - rig.position);
                return v;
            };
            cam.transform.position = new Vector3(0.4f, 1.5f, -2f);
            return cam;
        }

        internal static JSONClass Place(object fov)
        {
            var a = new JSONClass();
            a["mode"] = "place";
            a["position"] = P(3f, 1f, 3f);
            a["lookAt"] = P(0f, 1f, 0f);
            if (fov is float) a["fov"].AsFloat = (float)fov;
            else if (fov != null) a["fov"] = (string)fov;
            return a;
        }

        static JSONClass Frame(float? fov)
        {
            var a = new JSONClass();
            a["mode"] = "frame";
            a["lookAt"] = P(0f, 1f, 0f);
            var keys = new JSONArray();
            keys.Add(P(0f, 0.2f, 0f));
            keys.Add(P(0f, 1.8f, 0f));
            a["keyPoints"] = keys;
            if (fov.HasValue) a["fov"].AsFloat = fov.Value;
            return a;
        }

        [Fact]
        public void PlaceWithFovSetsVaMsOwnSettingAndReportsTheReadBack()
        {
            using (var w = new VamWorld())
            {
                Camera cam = Stage(w);
                JSONNode r = w.Bridge.T_CameraOp(Place(90f));

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal(90f, w.Controller.Stub_MonitorFovSetting);
                Assert.Equal(90f, cam.fieldOfView);
                Assert.Equal("90", r["content"]["fov"].Value);
                Assert.Equal("90", r["content"]["fovRequested"].Value);
            }
        }

        [Fact]
        public void EveryMoveReportsTheFovTheCameraRendersAt()
        {
            // No fov asked: the reply still says what lens the shot was scored through.
            using (var w = new VamWorld())
            {
                Camera cam = Stage(w);
                cam.fieldOfView = 55f;
                JSONNode r = w.Bridge.T_CameraOp(Place(null));

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal("55", r["content"]["fov"].Value);
                Assert.True(r["content"]["fovRequested"] == null
                            || r["content"]["fovRequested"].Value == "");
                Assert.Equal(0, w.Controller.Stub_MonitorFovSets);
            }
        }

        [Theory]
        [InlineData("0.5")]
        [InlineData("0.99")]
        [InlineData("120.01")]
        [InlineData("121")]
        [InlineData("NaN")]
        [InlineData("Infinity")]
        [InlineData("wide")]
        public void OutOfRangeOrNonFiniteFovIsRefusedAndNothingMoves(string fov)
        {
            using (var w = new VamWorld())
            {
                Camera cam = Stage(w);
                Vector3 before = cam.transform.position;
                JSONNode r = w.Bridge.T_CameraOp(Place(fov));

                Assert.False(r["ok"].AsBool, r.ToString(""));
                Assert.Equal("bad_request", r["category"].Value);
                Assert.Contains("1 to 120", r["error"].Value);
                Assert.Equal(before, cam.transform.position);
                Assert.Equal(0, w.Controller.Stub_MonitorFovSets);
            }
        }

        [Theory]
        [InlineData("1")]
        [InlineData("120")]
        public void TheRangeEndsAreAccepted(string fov)
        {
            using (var w = new VamWorld())
            {
                Stage(w);
                JSONNode r = w.Bridge.T_CameraOp(Place(fov));
                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal(fov, r["content"]["fov"].Value);
            }
        }

        [Theory]
        [InlineData("get")]
        [InlineData("reset")]
        public void FovOnGetOrResetIsRefused(string mode)
        {
            using (var w = new VamWorld())
            {
                Stage(w);
                JSONNode r = w.Bridge.T_CameraOp(Args.Of("mode", mode, "fov", "60"));

                Assert.False(r["ok"].AsBool, r.ToString(""));
                Assert.Equal("bad_request", r["category"].Value);
                Assert.Contains("fov", r["error"].Value);
                Assert.Equal(0, w.Controller.Stub_MonitorFovSets);
            }
        }

        [Fact]
        public void FovWhileTheWorldUiIsUpIsRefused()
        {
            // VaM renders at 40 while its world UI is open, whatever the setting says.
            using (var w = new VamWorld())
            {
                Camera cam = Stage(w);
                w.Controller.Stub_SetWorldUi(true);
                Vector3 before = cam.transform.position;
                JSONNode r = w.Bridge.T_CameraOp(Place(90f));

                Assert.False(r["ok"].AsBool, r.ToString(""));
                Assert.Equal("precondition_failed", r["category"].Value);
                Assert.Contains("world UI", r["error"].Value);
                Assert.Equal(before, cam.transform.position);
                Assert.Equal(0, w.Controller.Stub_MonitorFovSets);
            }
        }

        [Fact]
        public void AFovVaMDoesNotApplyIsAReadbackMismatchAndTheSettingIsPutBack()
        {
            using (var w = new VamWorld())
            {
                Camera cam = Stage(w);
                w.Controller.Stub_FovRendered = v => 40f;   // something forces the lens
                Vector3 before = cam.transform.position;
                JSONNode r = w.Bridge.T_CameraOp(Place(90f));

                Assert.False(r["ok"].AsBool, r.ToString(""));
                Assert.Equal("readback_mismatch", r["category"].Value);
                Assert.Equal("40", r["content"]["fov"].Value);
                Assert.Equal(before, cam.transform.position);
                Assert.Equal(40f, w.Controller.Stub_MonitorFovSetting);
            }
        }

        // ---- auto_reset: the fov is part of the view the reset puts back -------------------------

        static JSONNode Reset(VamWorld w) { return w.Bridge.T_CameraOp(Args.Of("mode", "reset")); }

        [Fact]
        public void AResetPutsTheUsersFovBack()
        {
            using (var w = new VamWorld())
            {
                Camera cam = Stage(w);
                w.Controller.monitorCameraFOV = 55f;          // the user's own setting
                w.Bridge.T_CameraOp(Place(90f));
                JSONNode r = Reset(w);

                Assert.True(r["content"]["fovRestored"].AsBool, r.ToString(""));
                Assert.Equal("55", r["content"]["fov"].Value);
                Assert.Equal(55f, w.Controller.Stub_MonitorFovSetting);
                Assert.Equal(55f, cam.fieldOfView);
            }
        }

        [Fact]
        public void TwoFovMovesResetToTheFovBeforeTheFirst()
        {
            using (var w = new VamWorld())
            {
                Camera cam = Stage(w);
                w.Controller.monitorCameraFOV = 55f;
                w.Bridge.T_CameraOp(Place(90f));
                w.Bridge.T_CameraOp(Place(70f));
                Reset(w);
                Assert.Equal(55f, cam.fieldOfView);
            }
        }

        [Fact]
        public void ASecondResetLeavesTheFovAlone()
        {
            using (var w = new VamWorld())
            {
                Stage(w);
                w.Bridge.T_CameraOp(Place(90f));
                Reset(w);
                int sets = w.Controller.Stub_MonitorFovSets;
                JSONNode r = Reset(w);
                Assert.False(r["content"]["fovRestored"].AsBool, r.ToString(""));
                Assert.Equal(sets, w.Controller.Stub_MonitorFovSets);
            }
        }

        [Fact]
        public void AMoveWithoutFovNeverWritesTheFovSetting()
        {
            // While the world UI is up VaM's getter reads 40. A fov-less move that snapshotted and
            // restored that would overwrite the user's real setting (60) with 40.
            using (var w = new VamWorld())
            {
                Stage(w);
                w.Controller.monitorCameraFOV = 60f;
                w.Controller.Stub_SetWorldUi(true);
                int sets = w.Controller.Stub_MonitorFovSets;
                w.Bridge.T_CameraOp(Place(null));
                Reset(w);
                Assert.Equal(sets, w.Controller.Stub_MonitorFovSets);
                Assert.Equal(60f, w.Controller.Stub_MonitorFovSetting);
            }
        }

        [Fact]
        public void AResetDoesNotOverrideAFovTheUserChangedSince()
        {
            using (var w = new VamWorld())
            {
                Stage(w);
                w.Bridge.T_CameraOp(Place(90f));              // auto_reset=false: no reset yet
                w.Controller.monitorCameraFOV = 70f;          // the user moves VaM's FOV slider
                JSONNode r = Reset(w);
                Assert.False(r["content"]["fovRestored"].AsBool, r.ToString(""));
                Assert.Equal(70f, w.Controller.Stub_MonitorFovSetting);
            }
        }

        [Fact]
        public void AUserWhoFliesAfterAnUnresetFovMoveKeepsTheFovTheyFlewWith()
        {
            // The user flying ends the displacement: the view they now have -- this fov included
            // -- is theirs, as the position snapshot treats it.
            using (var w = new VamWorld())
            {
                Camera cam = Stage(w);
                w.Bridge.T_CameraOp(Place(90f));
                Transform rig = w.Controller.navigationRig;
                rig.position = rig.position + new Vector3(-4f, 0f, 1f);   // the user flies
                w.Bridge.T_CameraOp(Place(null));
                Reset(w);
                Assert.Equal(90f, cam.fieldOfView);
            }
        }

        [Fact]
        public void AFovMoveAfterTheUserFlewStillResetsToTheirFov()
        {
            using (var w = new VamWorld())
            {
                Camera cam = Stage(w);
                w.Bridge.T_CameraOp(Place(90f));
                Transform rig = w.Controller.navigationRig;
                rig.position = rig.position + new Vector3(-4f, 0f, 1f);   // the user flies
                w.Bridge.T_CameraOp(Place(30f));
                Reset(w);
                Assert.Equal(90f, cam.fieldOfView);
            }
        }

        [Fact]
        public void ARestoreVaMDoesNotRenderIsNotReportedAsRestored()
        {
            // Verified by effect: the setting going back is not the camera going back.
            using (var w = new VamWorld())
            {
                Stage(w);
                w.Bridge.T_CameraOp(Place(90f));
                w.Controller.Stub_FovRendered = v => 90f;   // something now holds the lens at 90
                JSONNode r = Reset(w);
                Assert.False(r["content"]["fovRestored"].AsBool, r.ToString(""));
                Assert.Equal("90", r["content"]["fov"].Value);
            }
        }

        [Fact]
        public void AResetWhileTheWorldUiIsUpRestoresTheSettingVaMAppliesOnClose()
        {
            using (var w = new VamWorld())
            {
                Camera cam = Stage(w);
                w.Controller.monitorCameraFOV = 60f;
                w.Bridge.T_CameraOp(Place(90f));
                w.Controller.Stub_SetWorldUi(true);           // the user opens the scene browser
                JSONNode r = Reset(w);
                Assert.True(r["content"]["fovRestored"].AsBool, r.ToString(""));
                Assert.Equal(60f, w.Controller.Stub_MonitorFovSetting);
                w.Controller.Stub_SetWorldUi(false);
                Assert.Equal(60f, cam.fieldOfView);
            }
        }

        // ---- view-set: the same fov, set once for every angle --------------------------------------

        static JSONClass ViewSet(float? fov, string path)
        {
            var a = Frame(fov);
            a["mode"] = "view-set";
            var angles = new JSONArray();
            angles.Add(new JSONData("front"));
            a["angles"] = angles;
            if (path != null) a["path"] = path;
            return a;
        }

        [Fact]
        public void ViewSetSetsTheFovAndFitsWithIt()
        {
            float narrow, wide;
            using (var w = new VamWorld())
            {
                Camera cam = Stage(w);
                JSONNode r = w.Bridge.T_CameraOp(ViewSet(20f, null));
                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal(20f, cam.fieldOfView);
                Assert.Equal("20", r["content"]["fov"].Value);
                Assert.Equal("20", r["content"]["fovRequested"].Value);
                narrow = r["content"]["angles"][0]["fitDistance"].AsFloat;
            }
            using (var w = new VamWorld())
            {
                Stage(w);
                wide = w.Bridge.T_CameraOp(ViewSet(60f, null))["content"]["angles"][0]["fitDistance"]
                    .AsFloat;
            }
            Assert.True(narrow > wide * 2f, narrow + " vs " + wide);
        }

        [Fact]
        public void ViewSetCaptureAppliesTheFovAndReportsIt()
        {
            using (var w = new VamWorld())
            {
                Camera cam = Stage(w);
                JSONNode immediate = w.Bridge.T_CameraOp(ViewSet(75f, w.SavesPath("fov/set.jpg")));
                Assert.True(VamMcpBridge.T_IsAsyncPending(immediate), immediate.ToString(""));
                Assert.Equal(75f, cam.fieldOfView);   // set before the first angle is placed
                Coro.RunToCompletion(w.Bridge.Stub_StartedCoroutines[0]);
                JSONNode r = w.Bridge.LastReply;
                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal("75", r["content"]["fov"].Value);
                Assert.Equal("75", r["content"]["fovRequested"].Value);
                Assert.Equal(75f, cam.fieldOfView);   // left for the hub's reset to put back
            }
        }

        [Fact]
        public void ABusyLaneRefusalLeavesTheFovAlone()
        {
            using (var w = new VamWorld())
            {
                Camera cam = Stage(w);
                w.Bridge.T_CameraOp(ViewSet(null, w.SavesPath("fov/one.jpg")));   // holds the lane
                JSONNode r = w.Bridge.T_CameraOp(ViewSet(75f, w.SavesPath("fov/set.jpg")));
                Assert.Equal("queue_full", r["category"].Value);
                Assert.Equal(40f, cam.fieldOfView);
                Assert.Equal(0, w.Controller.Stub_MonitorFovSets);
            }
        }

        [Fact]
        public void AViewSetCaptureVaMDoesNotApplyReleasesTheLane()
        {
            using (var w = new VamWorld())
            {
                Stage(w);
                w.Controller.Stub_FovRendered = v => 40f;
                JSONNode r = w.Bridge.T_CameraOp(ViewSet(75f, w.SavesPath("fov/set.jpg")));
                Assert.Equal("readback_mismatch", r["category"].Value);
                Assert.False(w.Bridge.T_CaptureBusy);
                Assert.Empty(w.Bridge.Stub_StartedCoroutines);
            }
        }

        // ---- VaM's own FOV slider, and what a search, a drift or a failure must not lose --------

        [Fact]
        public void AFovOutsideVaMsSliderRangeIsStillApplied()
        {
            // VaM's setter moves its FOV slider, whose onValueChanged calls the setter back. A
            // Unity slider clamps to its range, so 110 on a 10..100 slider would come back 100: the
            // range is widened first.
            using (var w = new VamWorld())
            {
                Camera cam = Stage(w);
                var slider = w.Controller.Stub_WireFovSlider(10f, 100f, true);
                JSONNode r = w.Bridge.T_CameraOp(Place(110f));

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal(110f, cam.fieldOfView);
                Assert.Equal(110f, w.Controller.Stub_MonitorFovSetting);
                Assert.Equal(110f, slider.value);
                Assert.Equal(10f, slider.minValue);   // only widened as far as asked
            }
        }

        [Fact]
        public void AFovBelowVaMsSliderRangeIsStillApplied()
        {
            using (var w = new VamWorld())
            {
                Camera cam = Stage(w);
                w.Controller.Stub_WireFovSlider(10f, 100f, true);
                JSONNode r = w.Bridge.T_CameraOp(Place(5f));
                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal(5f, cam.fieldOfView);
            }
        }

        [Fact]
        public void AFractionalFovOnAWholeDegreeSliderIsRefusedWithTheReason()
        {
            using (var w = new VamWorld())
            {
                Stage(w);
                w.Controller.Stub_WireFovSlider(10f, 100f, true);
                int sets = w.Controller.Stub_MonitorFovSets;
                JSONNode r = w.Bridge.T_CameraOp(Place(72.5f));

                Assert.Equal("bad_request", r["category"].Value);
                Assert.Contains("whole degrees", r["error"].Value);
                Assert.Equal(sets, w.Controller.Stub_MonitorFovSets);
            }
        }

        [Fact]
        public void AFractionalFovIsAppliedWhenVaMsSliderTakesFractions()
        {
            using (var w = new VamWorld())
            {
                Camera cam = Stage(w);
                w.Controller.Stub_WireFovSlider(10f, 100f, false);
                Assert.True(w.Bridge.T_CameraOp(Place(72.5f))["ok"].AsBool);
                Assert.Equal(72.5f, cam.fieldOfView);
            }
        }

        [Fact]
        public void GetReportsVaMsFovSliderRange()
        {
            using (var w = new VamWorld())
            {
                Stage(w);
                w.Controller.Stub_WireFovSlider(10f, 100f, true);
                JSONNode s = w.Bridge.T_CameraOp(Args.Of("mode", "get"))["content"]["fovSlider"];
                Assert.Equal("10", s["min"].Value);
                Assert.Equal("100", s["max"].Value);
                Assert.Equal("true", s["wholeNumbers"].Value);
            }
        }

        [Fact]
        public void AutoSearchKeepsTheFovInTheReply()
        {
            // The search returns a fresh report, so fov/fovRequested are added after it.
            using (var w = new VamWorld())
            {
                Stage(w);
                var a = new JSONClass();
                a["mode"] = "orbit";
                a["lookAt"] = P(0f, 1f, 0f);
                a["distance"].AsFloat = 2f;
                a["fov"].AsFloat = 90f;
                a["autoSearch"] = "true";
                var keys = new JSONArray();
                keys.Add(P(0f, 1f, 0f));   // the stub's viewport reads it behind the camera
                a["keyPoints"] = keys;
                JSONNode c = w.Bridge.T_CameraOp(a)["content"];

                Assert.True(c["autoSearched"].AsBool, c.ToString(""));
                Assert.Equal("90", c["fov"].Value);
                Assert.Equal("90", c["fovRequested"].Value);
            }
        }

        [Fact]
        public void AskingForTheSettingsOwnValueResyncsADriftedCamera()
        {
            // VaM's setter returns early on an unchanged value. With the setting at 40 and a camera
            // something else left at 65, setting 40 alone would change nothing, so the op steps off
            // the value and back.
            using (var w = new VamWorld())
            {
                Camera cam = Stage(w);
                cam.fieldOfView = 65f;
                JSONNode r = w.Bridge.T_CameraOp(Place(40f));
                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal(40f, cam.fieldOfView);
                Assert.Equal(40f, w.Controller.Stub_MonitorFovSetting);
            }
        }

        [Fact]
        public void AFailedFovSetStillNoticesALaterUserFlight()
        {
            // The failed call has snapshotted the view, so it must also mark where the rig is. Not
            // marked, a later flight would go unseen and a reset would send the user back to the
            // view before it.
            using (var w = new VamWorld())
            {
                Camera cam = Stage(w);
                w.Controller.Stub_FovRendered = v => 40f;
                Assert.False(w.Bridge.T_CameraOp(Place(90f))["ok"].AsBool);
                w.Controller.Stub_FovRendered = null;
                Transform rig = w.Controller.navigationRig;
                rig.position = rig.position + new Vector3(-4f, 0f, 1f);   // the user flies
                Vector3 users = cam.transform.position;
                w.Bridge.T_CameraOp(Place(null));
                Reset(w);
                Assert.True((cam.transform.position - users).magnitude < 0.01f,
                    (cam.transform.position - users).magnitude + " m from where the user flew");
            }
        }

        [Fact]
        public void AMoveThatCannotBePlacedPutsTheFovBack()
        {
            // A placement refused as not finite (a NaN cast distance) comes after the fov is set.
            using (var w = new VamWorld())
            {
                Camera cam = Stage(w);
                var wall = new Atom { uid = "Wall", type = "Cube" };
                var col = new Collider { name = "wall" };
                col.Stub_Parent = wall;
                var hit = new RaycastHit();
                hit.collider = col;
                hit.distance = float.NaN;
                Physics.Stub_SphereCastAll = new[] { hit };
                JSONNode r = w.Bridge.T_CameraOp(Place(90f));

                Assert.False(r["ok"].AsBool, r.ToString(""));
                Assert.Equal(40f, cam.fieldOfView);
                Assert.Equal(40f, w.Controller.Stub_MonitorFovSetting);
            }
        }

        [Fact]
        public void ASecondResetAfterAFovEqualToTheUsersLeavesTheFovAlone()
        {
            // A fov equal to the user's own reads as "not changed since", so only clearing the
            // snapshot stops a second reset from restoring again.
            using (var w = new VamWorld())
            {
                Stage(w);
                w.Bridge.T_CameraOp(Place(40f));
                Reset(w);
                JSONNode r = Reset(w);
                Assert.False(r["content"]["fovRestored"].AsBool, r.ToString(""));
            }
        }

        [Fact]
        public void FrameFitsWithTheFovItSets()
        {
            using (var w = new VamWorld())
            {
                Stage(w);
                float narrow = w.Bridge.T_CameraOp(Frame(20f))["content"]["fitDistance"].AsFloat;
                float wide = w.Bridge.T_CameraOp(Frame(60f))["content"]["fitDistance"].AsFloat;
                // Same subject, a narrower lens must stand further back.
                Assert.True(narrow > wide * 2f, narrow + " vs " + wide);
            }
        }

        [Fact]
        public void FrameWithoutFovFitsWithTheCamerasCurrentFovNotAnAssumed40()
        {
            float given, current;
            using (var w = new VamWorld())
            {
                Stage(w);
                given = w.Bridge.T_CameraOp(Frame(20f))["content"]["fitDistance"].AsFloat;
            }
            using (var w = new VamWorld())
            {
                Camera cam = Stage(w);
                cam.fieldOfView = 20f;
                JSONNode c = w.Bridge.T_CameraOp(Frame(null))["content"];
                current = c["fitDistance"].AsFloat;
                Assert.Equal("20", c["fov"].Value);
            }
            Assert.Equal(given, current, 4);
        }
    }
}
