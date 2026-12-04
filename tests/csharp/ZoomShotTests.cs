// P6-05: zoom_shot -- a zoomed shot from the USER's viewpoint without moving the user's camera.
//
// MECHANISM = VaM's OWN screenshot path, IL-verified 2026-10-09: VaM never calls Camera.Render() for
// a screenshot (ProcessSaveScreenshot / ProcessHiResScreenshot); it ENABLES its screenshot camera so it
// renders in the normal pipeline into its targetTexture, then reads that texture. A manual Render() is
// what drops Person skin (the black-silhouette trap), so this op must NEVER call it.
//
// User decision (2026-10-09): if the off-screen frame comes out skin-blank, REFUSE with the evidence --
// never fall back to moving the user's camera.
using System.Collections;
using System.IO;
using SimpleJSON;
using UnityEngine;
using Xunit;

namespace VamMcp.Tests
{
    public class ZoomShotTests
    {
        sealed class Rig
        {
            public Camera Main;
            public Camera Borrowed;
        }

        static Rig Stage(VamWorld w)
        {
            Camera main = w.StageCameraRig();
            main.transform.position = new Vector3(0f, 1.6f, 2f);
            main.fieldOfView = 40f;
            var borrowed = new Camera { fieldOfView = 25f, enabled = false };
            borrowed.transform.position = new Vector3(9f, 9f, 9f);
            w.Controller.hiResScreenshotCamera = borrowed;
            var atom = new Atom { uid = "Person", type = "Person" };
            atom.linkableRigidbodies = new[]
            {
                new Rigidbody { name = "head", position = new Vector3(0f, 1.6f, 0f),
                                transform = new Transform() },
            };
            w.Controller.Stub_Atoms["Person"] = atom;
            return new Rig { Main = main, Borrowed = borrowed };
        }

        static JSONClass Shot(VamWorld w, params object[] kv)
        {
            var a = Args.Of("path", w.SavesPath("zoom.jpg"));
            var t = new JSONClass();
            t["atom"] = "Person";
            t["bodyPart"] = "head";
            a["target"] = t;
            for (int i = 0; i + 1 < kv.Length; i += 2)
                a[(string)kv[i]] = System.Convert.ToString(
                    kv[i + 1], System.Globalization.CultureInfo.InvariantCulture);
            return a;
        }

        static JSONNode Run(VamWorld w, JSONClass args)
        {
            JSONNode immediate = w.Bridge.T_ZoomShotOp(args, "r");
            if (!VamMcpBridge.T_IsAsyncPending(immediate)) return immediate;
            Coro.RunToCompletion(w.Bridge.Stub_StartedCoroutines[0]);
            return w.Bridge.LastReply;
        }

        // Lit everywhere (the default varying source is fine), or a dark centre on a lit frame.
        static void SkinBlank()
        {
            Texture2D.Stub_PixelSource = (x, y) =>
            {
                bool centre = x > 200 && x < 560 && y > 200 && y < 560;
                float l = centre ? 0.01f : 0.6f;
                return new Color { r = l, g = l, b = l };
            };
        }

        [Fact]
        public void ALitFrameIsWrittenFromTheUSERSViewpoint()
        {
            using (var w = new VamWorld())
            {
                Rig r = Stage(w);
                JSONNode res = Run(w, Shot(w, "size", 768));
                JSONNode c = res["content"];

                Assert.True(res["ok"].AsBool, res.ToString(""));
                Assert.True(File.Exists(w.SavesPath("zoom.jpg")));
                Assert.Equal("1.6", c["from"][1].Value);   // the main camera's position
                Assert.Equal("15", c["fov"].Value);        // default zoom
                Assert.Equal(768, c["w"].AsInt);
            }
        }

        // G-017: zoom's fov shares camera's meaning AND range (vertical degrees, 1..120). 95 was
        // the width the gap asked for; the old cap of 90 sent it back to 15 without a word.
        [Theory]
        [InlineData("95", "95")]
        [InlineData("120", "120")]
        [InlineData("1", "1")]
        [InlineData("121", "15")]
        [InlineData("0.5", "15")]
        public void TheZoomFovRangeIsTheCameraRange(string asked, string rendered)
        {
            using (var w = new VamWorld())
            {
                Stage(w);
                JSONNode res = Run(w, Shot(w, "fov", asked));
                Assert.True(res["ok"].AsBool, res.ToString(""));
                Assert.Equal(rendered, res["content"]["fov"].Value);
            }
        }

        [Fact]
        public void ItShootsFromTheCANONICALViewpointAndReportsTheHudOffset()
        {
            // Camera review I2 follow-up: VaM slides the desktop view sideways while its main HUD is
            // open (MonitorRig.localPosition.x). Screenshots and camera place/get work at the
            // canonical rig, so a zoom from the LIVE position came from a different viewpoint than
            // the screenshot beside it. It now shoots from the canonical one, says how far the live
            // view sits from it, and leaves the user's view exactly as it was.
            using (var w = new VamWorld())
            {
                Rig r = Stage(w);
                w.RigOffsetX = 0.15f;
                r.Main.transform.position = new Vector3(0.15f, 1.6f, 2f);   // live: HUD offset in
                w.Controller.MonitorRig.Stub_OnLocalPositionSet = (was, now) =>
                {
                    r.Main.transform.position = r.Main.transform.position
                        + new Vector3(now.x - was.x, 0f, 0f);
                };

                JSONNode res = Run(w, Shot(w));
                JSONNode c = res["content"];

                Assert.True(res["ok"].AsBool, res.ToString(""));
                Assert.Equal(0f, c["from"][0].AsFloat, 3);
                Assert.Equal(0.15f, c["fromLive"][0].AsFloat, 3);
                Assert.Equal(0.15f, c["hudOffsetMeters"].AsFloat, 3);
                Assert.Equal(0.15f, c["monitorRigOffsetNormalized"].AsFloat, 3);
                Assert.Equal(0.15f, w.RigOffsetX, 3);                       // the user's view kept
                Assert.Equal(0.15f, r.Main.transform.position.x, 3);
            }
        }

        [Fact]
        public void TheBorrowedCameraRendersFromTheCanonicalPosition()
        {
            // Review M5: the reply's `from` is a claim; this reads where the camera WAS at render.
            using (var w = new VamWorld())
            {
                Rig r = Stage(w);
                w.RigOffsetX = 0.15f;
                r.Main.transform.position = new Vector3(0.15f, 1.6f, 2f);
                w.Controller.MonitorRig.Stub_OnLocalPositionSet = (was, now) =>
                {
                    r.Main.transform.position = r.Main.transform.position
                        + new Vector3(now.x - was.x, 0f, 0f);
                };
                float renderedX = float.NaN;

                RunWithVaMOverriding(w, r, Shot(w),
                    () => renderedX = r.Borrowed.transform.position.x);

                Assert.Equal(0f, renderedX, 3);
            }
        }

        [Fact]
        public void WithTheMenuClosedTheOffsetIsZero()
        {
            using (var w = new VamWorld())
            {
                Stage(w);
                JSONNode c = Run(w, Shot(w))["content"];
                Assert.Equal(0f, c["hudOffsetMeters"].AsFloat, 5);
                Assert.Equal(0f, c["monitorRigOffsetNormalized"].AsFloat, 5);
            }
        }

        [Fact]
        public void ARefusedZoomDoesNotTouchTheRig()
        {
            // Review M4: the lane is claimed first, so a refused call writes nothing.
            using (var w = new VamWorld())
            {
                Stage(w);
                w.RigOffsetX = 0.15f;
                int writes = 0;
                w.Controller.MonitorRig.Stub_OnLocalPositionSet = (was, now) => writes++;
                w.Bridge.T_ZoomShotOp(Shot(w), "first");   // holds the capture lane

                JSONNode second = w.Bridge.T_ZoomShotOp(Shot(w), "second");

                Assert.Equal("queue_full", second["category"].Value);
                Assert.Equal(2, writes);   // the first call's normalise + restore only
            }
        }

        [Fact]
        public void ItNEVERCallsCameraRenderTheBlackSkinTrap()
        {
            using (var w = new VamWorld())
            {
                Rig r = Stage(w);
                Run(w, Shot(w));
                Assert.True(r.Borrowed.transform.Stub_LookAtCalls > 0, "the shot never ran");
                Assert.Equal(0, r.Borrowed.Stub_RenderCalls);
                Assert.Equal(0, r.Main.Stub_RenderCalls);
            }
        }

        [Fact]
        public void TheBorrowedCameraIsRESTOREDExactly()
        {
            using (var w = new VamWorld())
            {
                Rig r = Stage(w);
                Run(w, Shot(w));

                Assert.True(r.Borrowed.transform.Stub_LookAtCalls > 0, "the shot never ran");
                Assert.False(r.Borrowed.enabled);
                Assert.Equal(9f, r.Borrowed.transform.position.x);
                Assert.Equal(25f, r.Borrowed.fieldOfView);
                Assert.Null(r.Borrowed.targetTexture);
            }
        }

        [Fact]
        public void TheBorrowedCameraIsRestoredEvenWhenTheShotIsREFUSED()
        {
            using (var w = new VamWorld())
            {
                Rig r = Stage(w);
                SkinBlank();
                Run(w, Shot(w));

                Assert.True(r.Borrowed.transform.Stub_LookAtCalls > 0, "the shot never ran");
                Assert.False(r.Borrowed.enabled);
                Assert.Equal(25f, r.Borrowed.fieldOfView);
                Assert.Null(r.Borrowed.targetTexture);
            }
        }

        [Fact]
        public void TheUSERSCameraIsNeverTouched()
        {
            using (var w = new VamWorld())
            {
                Rig r = Stage(w);
                Run(w, Shot(w));

                Assert.True(r.Borrowed.transform.Stub_LookAtCalls > 0, "the shot never ran");
                Assert.Equal(2f, r.Main.transform.position.z);
                Assert.Equal(40f, r.Main.fieldOfView);
                Assert.Equal(0, r.Main.transform.Stub_LookAtCalls);
            }
        }

        [Fact]
        public void ASKINBLANKFrameIsRefusedWithTheEvidence()
        {
            using (var w = new VamWorld())
            {
                Stage(w);
                SkinBlank();
                JSONNode res = Run(w, Shot(w));

                Assert.Equal("indeterminate", res["category"].Value);
                Assert.True(res["content"]["centerLuminance"].AsFloat < 0.05f, res.ToString(""));
                Assert.True(res["content"]["frameLuminance"].AsFloat > 0.3f);
                Assert.Contains("vam_core_capture mode view", res["error"].Value);
                Assert.False(File.Exists(w.SavesPath("zoom.jpg")), "a refused shot was still written");
            }
        }

        [Fact]
        public void AnUnresolvedTargetIsAnErrorBeforeAnythingMoves()
        {
            using (var w = new VamWorld())
            {
                Rig r = Stage(w);
                var a = Shot(w);
                a["target"]["bodyPart"] = "tail";
                JSONNode res = w.Bridge.T_ZoomShotOp(a, "r");

                Assert.Equal("item_missing", res["category"].Value);
                Assert.Equal(9f, r.Borrowed.transform.position.x);
            }
        }

        [Fact]
        public void APathOutsideSavesIsRefused()
        {
            using (var w = new VamWorld())
            {
                Stage(w);
                var a = Shot(w);
                a["path"] = "AddonPackages/x.jpg";
                Assert.Equal("permission_denied", w.Bridge.T_ZoomShotOp(a, "r")["category"].Value);
            }
        }

        [Fact]
        public void NoVaMScreenshotCameraIsIndeterminate()
        {
            using (var w = new VamWorld())
            {
                Stage(w);
                w.Controller.hiResScreenshotCamera = null;
                Assert.Equal("indeterminate", w.Bridge.T_ZoomShotOp(Shot(w), "r")["category"].Value);
            }
        }

        [Fact]
        public void ItSharesTheSingleCaptureLane()
        {
            using (var w = new VamWorld())
            {
                Stage(w);
                // A REAL capture in flight (T_SetCaptureBusy alone has no start time, so the lane
                // would correctly be reclaimed as stuck).
                w.Bridge.T_ScreenshotAsync(Args.Of("path", w.SavesPath("first.jpg")), "r0");
                Assert.Equal("queue_full", w.Bridge.T_ZoomShotOp(Shot(w), "r")["category"].Value);
            }
        }

        [Fact]
        public void ItIsReachableThroughDispatch()
        {
            using (var w = new VamWorld())
            {
                Stage(w);
                var payload = new JSONClass();
                payload["tool"] = "offscreen_capture";
                payload["arguments"] = Shot(w);
                Assert.True(VamMcpBridge.T_IsAsyncPending(w.Bridge.T_Dispatch(payload, "r1")));
            }
        }

        // --- live finding 2026-10-09: VaM repositions its screenshot camera every frame ---------

        /// <summary>Plays VaM: every frame something re-poses the borrowed camera the way the user's
        /// view faces (straight ahead), then the render runs the pre-cull callbacks, then the
        /// end-of-frame read. `afterRender` can override again AFTER the render, to model a pose the
        /// pin cannot win.</summary>
        static JSONNode RunWithVaMOverriding(VamWorld w, Rig r, JSONClass args,
                                             System.Action afterRender = null)
        {
            JSONNode immediate = w.Bridge.T_ZoomShotOp(args, "r");
            if (!VamMcpBridge.T_IsAsyncPending(immediate)) return immediate;
            IEnumerator routine = w.Bridge.Stub_StartedCoroutines[0];
            for (int i = 0; i < 1000 && routine.MoveNext(); i++)
            {
                Time.frameCount++;
                // VaM's per-frame follow: straight ahead, wherever our coroutine aimed it.
                r.Borrowed.transform.forward = new Vector3(0f, 0f, -1f);
                if (routine.Current is WaitForEndOfFrame)
                {
                    Camera.Stub_RenderEnabled(r.Borrowed);
                    if (afterRender != null) afterRender();
                }
            }
            return w.Bridge.LastReply;
        }

        [Fact]
        public void TheShotLANDSOnTheTargetEvenThoughVaMRepositionsTheCameraEveryFrame()
        {
            using (var w = new VamWorld())
            {
                Rig r = Stage(w);
                // Aim somewhere that "straight ahead" from the user's position would NOT see.
                var a = Shot(w);
                a["target"] = new JSONClass();
                var world = new JSONArray();
                world.Add(new JSONData(3f)); world.Add(new JSONData(1.6f)); world.Add(new JSONData(2f));
                a["target"]["world"] = world;

                JSONNode res = RunWithVaMOverriding(w, r, a);

                Assert.True(res["ok"].AsBool, res.ToString(""));
                // A MISSING aimErrorDeg reads as 0 -- the false zero -- so it must be present.
                Assert.NotEqual("", res["content"]["aimErrorDeg"].Value);
                Assert.True(res["content"]["aimErrorDeg"].AsFloat < 1f, res.ToString(""));
                Assert.Null(Camera.onPreCull);   // the pin is removed afterwards
            }
        }

        [Fact]
        public void AnAimThatDidNotLandIsREFUSEDWithTheMeasuredError()
        {
            // The live failure: a shot of the WAIST returned as a successful shot of the HEAD.
            using (var w = new VamWorld())
            {
                Rig r = Stage(w);
                var a = Shot(w);
                a["target"] = new JSONClass();
                var world = new JSONArray();
                world.Add(new JSONData(3f)); world.Add(new JSONData(1.6f)); world.Add(new JSONData(2f));
                a["target"]["world"] = world;

                JSONNode res = RunWithVaMOverriding(w, r, a,
                    () => r.Borrowed.transform.forward = new Vector3(0f, 0f, -1f));

                Assert.Equal("indeterminate", res["category"].Value);
                Assert.True(res["content"]["aimErrorDeg"].AsFloat > 10f, res.ToString(""));
                Assert.False(File.Exists(w.SavesPath("zoom.jpg")), "a mis-aimed shot was written");
                Assert.Null(Camera.onPreCull);
            }
        }
    }
}
