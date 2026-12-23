// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// View-set CAPTURE. `view-set` scores N angles in one call; with `path` it also captures each known
// angle and composes ONE strip -- inside the call, because the hub restores the user's view
// (auto_reset) the moment the call returns. Each image must be read from the placement its row
// reports, through the same backbuffer path a screenshot uses.
using System.Collections.Generic;
using System.IO;
using SimpleJSON;
using UnityEngine;
using Xunit;

namespace VamMcp.Tests
{
    public class ViewSetCaptureTests
    {
        static JSONClass P(float x, float y, float z)
        {
            var p = new JSONClass();
            p["x"].AsFloat = x; p["y"].AsFloat = y; p["z"].AsFloat = z;
            return p;
        }

        static JSONClass ViewSet(string path, params string[] angles)
        {
            var args = new JSONClass();
            args["mode"] = "view-set";
            // A subject with HEIGHT: one point has no extent, so FitDistance would put every
            // angle's camera on the subject itself.
            var keys = new JSONArray();
            keys.Add(P(0f, 0.2f, 0f));
            keys.Add(P(0f, 1.8f, 0f));
            args["keyPoints"] = keys;
            var arr = new JSONArray();
            foreach (string a in angles) arr.Add(new JSONData(a));
            args["angles"] = arr;
            if (path != null) args["path"] = path;
            return args;
        }

        static JSONNode Run(VamWorld w, JSONClass args)
        {
            JSONNode immediate = w.Bridge.T_CameraOp(args);
            Assert.True(VamMcpBridge.T_IsAsyncPending(immediate), immediate.ToString(""));
            Coro.RunToCompletion(w.Bridge.Stub_StartedCoroutines[0]);
            return w.Bridge.LastReply;
        }

        [Fact]
        public void A_capture_dispatched_by_the_hub_answers_the_request_that_asked_for_it()
        {
            // The op registry hands every handler the frame's request id. A deferred reply under
            // any other id is an answer the hub never reads (and a timeout it can't explain), so
            // drive the capture through Dispatch, as a hub frame arrives.
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                var payload = new JSONClass();
                payload["tool"] = "camera";
                payload["arguments"] = ViewSet(w.SavesPath("d/set.jpg"), "front");
                JSONNode immediate = w.Bridge.T_Dispatch(payload, "frame-41");
                Assert.True(VamMcpBridge.T_IsAsyncPending(immediate), immediate.ToString(""));
                Coro.RunToCompletion(w.Bridge.Stub_StartedCoroutines[0]);
                Assert.Equal(1, w.Bridge.ReplyCountFor("frame-41"));
                Assert.Single(w.Bridge.Replies);
                Assert.True(w.Bridge.LastReply["ok"].AsBool, w.Bridge.LastReply.ToString(""));
            }
        }

        [Fact]
        public void EachKnownAngleGetsAnImageAndTheyShareOneStrip()
        {
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                JSONNode r = Run(w, ViewSet(w.SavesPath("v/set.jpg"), "front", "bogus", "back"));
                JSONNode c = r["content"];

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.True(c["captured"].AsBool);
                Assert.True(File.Exists(w.SavesPath("v/set_front.jpg")));
                Assert.True(File.Exists(w.SavesPath("v/set_back.jpg")));
                Assert.True(File.Exists(w.SavesPath("v/set.jpg")), "the strip");
                Assert.EndsWith("v/set_front.jpg", c["angles"][0]["image"].Value);
                Assert.Equal("unknown angle name", c["angles"][1]["error"].Value);
                Assert.Equal("", c["angles"][1]["image"].Value);   // skipped, never substituted
                Assert.EndsWith("v/set.jpg", c["strip"].Value);
                Assert.Equal(2 * c["frameW"].AsInt, c["w"].AsInt);   // two frames, side by side
            }
        }

        [Fact]
        public void EachImageIsReadFromItsOwnAngle()
        {
            using (var w = new VamWorld())
            {
                Camera cam = w.StageCameraRig();
                // In VaM the camera is a CHILD of navigationRig: placement moves the rig and the
                // camera comes with it. The stub's two transforms are independent, so make the
                // camera follow the rig -- otherwise every placement re-adds its whole offset.
                Transform rig = w.Controller.navigationRig;
                rig.Stub_OnPositionSet = v =>
                {
                    cam.transform.position = cam.transform.position + (v - rig.position);
                    return v;
                };
                // The first read in each FRAME: one capture may read the backbuffer more than once.
                var at = new List<Vector3>();
                int lastFrame = -1;
                Texture2D.Stub_OnReadPixels = () =>
                {
                    if (Time.frameCount == lastFrame) return;
                    lastFrame = Time.frameCount;
                    at.Add(cam.transform.position);
                };
                try
                {
                    JSONNode c = Run(w, ViewSet(w.SavesPath("a.jpg"), "front", "back"))["content"];

                    Assert.Equal(2, at.Count);
                    // front and back are on opposite sides of the subject.
                    Assert.True(at[0].z * at[1].z < 0f, at[0].x + "," + at[0].y + "," + at[0].z + " vs " + at[1].x + "," + at[1].y + "," + at[1].z);
                    Assert.True(c["captured"].AsBool);
                }
                finally { Texture2D.Stub_OnReadPixels = null; }
            }
        }

        [Fact]
        public void TheUsersViewIsSnapshottedBeforeTheCaptureTouchesTheRig()
        {
            // The routine normalises VaM's UI-open rig offset (and may hide the UI) before its
            // first placement; a snapshot taken there would record the view WITHOUT the offset, and
            // every later reset of that displacement would land shifted.
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                w.RigOffsetX = 0.3f;

                w.Bridge.T_CameraOp(ViewSet(w.SavesPath("s.jpg"), "front"));

                // Before the routine has run a single step.
                Assert.True(w.Bridge.T_ViewSnapshotTaken);
            }
        }

        [Fact]
        public void AnotherCameraMoveIsRefusedWhileACaptureRuns()
        {
            // A move mid-capture would be saved under the NEXT angle's label, then overridden by
            // the capture's own placement.
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                w.Bridge.T_CameraOp(ViewSet(w.SavesPath("r.jpg"), "front", "back"));
                var place = new JSONClass();
                place["mode"] = "place";
                place["position"] = P(0f, 1.5f, -3f);
                place["lookAt"] = P(0f, 1.5f, 0f);

                Assert.Equal("queue_full", w.Bridge.T_CameraOp(place)["category"].Value);
                var get = new JSONClass();
                get["mode"] = "get";
                Assert.True(w.Bridge.T_CameraOp(get)["ok"].AsBool);   // reading is harmless
            }
        }

        [Fact]
        public void AResetMidCaptureStopsItAndRestoresTheView()
        {
            // The hub sends a reset when it stops waiting (a timeout, say). The capture must
            // not keep teleporting the user's view through the remaining angles.
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                int reads = 0;
                Texture2D.Stub_OnReadPixels = () => reads++;
                try
                {
                    w.Bridge.T_CameraOp(ViewSet(w.SavesPath("x.jpg"), "front", "back", "left"));
                    var reset = new JSONClass();
                    reset["mode"] = "reset";
                    JSONNode r = w.Bridge.T_CameraOp(reset);
                    Assert.True(r["ok"].AsBool, r.ToString(""));

                    Coro.RunToCompletion(w.Bridge.Stub_StartedCoroutines[0]);
                    JSONNode sent = w.Bridge.LastReply;

                    Assert.False(sent["ok"].AsBool);
                    Assert.True(sent["content"]["aborted"].AsBool, sent.ToString(""));
                    Assert.True(sent["content"]["viewRestored"].AsBool);
                    Assert.Equal(0, reads);                       // no angle was captured
                    Assert.Equal(0, sent["content"]["angles"].Count);   // ...or even placed
                    Assert.False(w.Bridge.T_CaptureBusy);
                }
                finally { Texture2D.Stub_OnReadPixels = null; }
            }
        }

        [Fact]
        public void AResetAfterAnAngleWasPlacedPutsTheCameraBackWhereTheUserHadIt()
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
                cam.transform.position = new Vector3 { x = 0.4f, y = 1.5f, z = -2f };
                Vector3 users = cam.transform.position;

                w.Bridge.T_CameraOp(ViewSet(w.SavesPath("z.jpg"), "front", "back"));
                var routine = w.Bridge.Stub_StartedCoroutines[0];
                Coro.Step(routine, 1);                       // angle 0 placed: the view moved
                Assert.True((cam.transform.position - users).magnitude > 0.1f);

                var reset = new JSONClass();
                reset["mode"] = "reset";
                w.Bridge.T_CameraOp(reset);
                Coro.RunToCompletion(routine);

                Assert.True((cam.transform.position - users).magnitude < 0.01f,
                    "camera left " + (cam.transform.position - users).magnitude + " m away");
                Assert.False(w.Bridge.T_ViewSnapshotTaken);   // the abort's reset ended the displacement
            }
        }

        [Theory]
        [InlineData(true)]     // the camera goes back to the user's own height
        [InlineData(false)]    // anything else that moves the rig while the capture runs
        public void ARigMovedBetweenTwoAnglesIsNotTheUsersNewView(bool toTheUsersHeight)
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
                cam.transform.position = new Vector3 { x = 0.4f, y = 1.6f, z = -2f };
                Vector3 users = cam.transform.position;

                w.Bridge.T_CameraOp(ViewSet(w.SavesPath("h.jpg"), "front", "back"));
                var routine = w.Bridge.Stub_StartedCoroutines[0];
                Coro.Step(routine, 1);                       // angle 0 placed
                rig.position = rig.position + (toTheUsersHeight
                    ? new Vector3(0f, users.y - cam.transform.position.y, 0f)
                    : new Vector3(0.3f, 0.2f, 0f));
                Coro.RunToCompletion(routine);
                Assert.True(w.Bridge.LastReply["ok"].AsBool, w.Bridge.LastReply.ToString(""));
                var reset = new JSONClass();
                reset["mode"] = "reset";
                w.Bridge.T_CameraOp(reset);

                Assert.True((cam.transform.position - users).magnitude < 0.01f,
                    "camera left " + (cam.transform.position - users).magnitude + " m away");
            }
        }

        [Fact]
        public void EachRowSaysWhichFrameItWasReadOn()
        {
            // The frame numbers are how a caller can see that each angle was read on its own frame.
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                JSONNode c = Run(w, ViewSet(w.SavesPath("f.jpg"), "front", "back"))["content"];
                int f0 = c["angles"][0]["frameNumber"].AsInt, f1 = c["angles"][1]["frameNumber"].AsInt;
                Assert.True(f1 > f0, f0 + " then " + f1);
                Assert.Equal(2, c["frameNumbers"].Count);
            }
        }

        [Fact]
        public void TheCaptureLaneIsClaimedAndReleased()
        {
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                JSONNode immediate = w.Bridge.T_CameraOp(ViewSet(w.SavesPath("l.jpg"), "front"));
                Assert.True(VamMcpBridge.T_IsAsyncPending(immediate));
                Assert.True(w.Bridge.T_CaptureBusy);

                Coro.RunToCompletion(w.Bridge.Stub_StartedCoroutines[0]);
                Assert.False(w.Bridge.T_CaptureBusy);
            }
        }

        [Fact]
        public void ABusyLaneRefusesBeforeAnythingMoves()
        {
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                w.Bridge.T_CameraOp(ViewSet(w.SavesPath("one.jpg"), "front"));
                JSONNode second = w.Bridge.T_CameraOp(ViewSet(w.SavesPath("two.jpg"), "front"));
                Assert.Equal("queue_full", second["category"].Value);
            }
        }

        [Fact]
        public void APathOutsideSavesIsRefused()
        {
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                JSONNode r = w.Bridge.T_CameraOp(ViewSet("AddonPackages/x.jpg", "front"));
                Assert.Equal("permission_denied", r["category"].Value);
                Assert.False(w.Bridge.T_CaptureBusy);
            }
        }

        // `path` on place / orbit / frame captures the placed view (CameraMoveCaptureTests); get
        // and reset refuse it.

        [Fact]
        public void TooManyAnglesToCaptureAreRefused()
        {
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                var names = new string[17];
                for (int i = 0; i < names.Length; i++) names[i] = "front";
                JSONNode r = w.Bridge.T_CameraOp(ViewSet(w.SavesPath("m.jpg"), names));
                Assert.Equal("bad_request", r["category"].Value);
                Assert.False(w.Bridge.T_CaptureBusy);
            }
        }

        [Fact]
        public void WithoutAPathViewSetAnswersAtOnceAndCapturesNothing()
        {
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                JSONNode r = w.Bridge.T_CameraOp(ViewSet(null, "front"));
                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.False(r["content"]["captured"].AsBool);
                Assert.Empty(w.Bridge.Stub_StartedCoroutines);
            }
        }

        [Fact]
        public void TheIgnoreListAppliesWhileTheCaptureRuns()
        {
            // CameraOp clears the ignore list when it RETURNS -- before the coroutine places a single
            // angle. Without its own copy, a room the caller ignored would block every captured shot.
            using (var w = new VamWorld())
            {
                Camera cam = w.StageCameraRig();
                cam.Stub_ViewportPoint = new Vector3(0.5f, 0.5f, 3f);
                w.Controller.Stub_Atoms["Girl"] = new Atom { uid = "Girl", type = "Person" };
                var room = new Atom { uid = "Room", type = "CustomUnityAsset" };
                w.Controller.Stub_Atoms["Room"] = room;
                var wall = new Collider { name = "wall" };
                wall.Stub_Parent = room;
                var h = new RaycastHit();
                h.collider = wall;
                h.distance = 0.5f;
                Physics.Stub_RaycastAll = new[] { h };

                var args = ViewSet(w.SavesPath("i.jpg"), "front");
                var subj = new JSONArray();
                subj.Add(new JSONData("Girl"));
                args["subjects"] = subj;
                var ig = new JSONArray();
                ig.Add(new JSONData("Room"));
                args["ignore"] = ig;

                JSONNode c = Run(w, args)["content"];

                Assert.True(c["angles"][0]["allVisible"].AsBool, c.ToString(""));
            }
        }

        [Fact]
        public void AStoppedCapturePutsTheViewBackOnlyOnceTheUiItHidIsShownAgain()
        {
            // Showing the UI moves VaM's desktop view sideways, and the view it goes back to was
            // recorded with the UI open.
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                JSONClass args = ViewSet(w.SavesPath("u.jpg"), "front", "back");
                args["includeUi"] = "false";
                w.Bridge.T_CameraOp(args);
                Coro.Step(w.Bridge.Stub_StartedCoroutines[0], 1);
                Assert.False(w.MonitorUiVisible);
                var reset = new JSONClass();
                reset["mode"] = "reset";
                w.Bridge.T_CameraOp(reset);
                bool? shown = null;
                w.Controller.navigationRig.Stub_OnPositionSet = v => { shown = w.MonitorUiVisible; return v; };

                Coro.RunToCompletion(w.Bridge.Stub_StartedCoroutines[0]);

                Assert.True(shown, "the view was put back while the UI was still hidden");
            }
        }

        [Theory]
        [InlineData(true)]
        [InlineData(false)]   // no other capture asks for the lane: the camera takes it back itself
        public void AStuckCaptureDoesNotBlockTheCameraForever(bool anotherCaptureFirst)
        {
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                w.Bridge.T_CameraOp(ViewSet(w.SavesPath("s.jpg"), "front", "back"));   // never resumes
                w.Bridge.T_BackdateCaptureBusy(120000);
                if (anotherCaptureFirst)
                    w.Bridge.T_ScreenshotAsync(Args.Of("path", w.SavesPath("b.jpg")), "next");

                var reset = new JSONClass();
                reset["mode"] = "reset";
                JSONNode r = w.Bridge.T_CameraOp(reset);

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.DoesNotContain("deferred", r.ToString(""));
                Assert.Equal(anotherCaptureFirst, w.Bridge.T_CaptureBusy);
            }
        }

        [Fact]
        public void AStoppedCaptureThatCannotPutTheViewBackSaysSo()
        {
            using (var w = new VamWorld())
            {
                Camera cam = w.StageCameraRig();
                Transform rig = w.Controller.navigationRig;
                bool follows = true;
                rig.Stub_OnPositionSet = v =>
                {
                    if (follows) cam.transform.position = cam.transform.position + (v - rig.position);
                    return v;
                };
                cam.transform.position = new Vector3 { x = 0.4f, y = 1.5f, z = -2f };
                w.Bridge.T_CameraOp(ViewSet(w.SavesPath("z.jpg"), "front", "back"));
                var routine = w.Bridge.Stub_StartedCoroutines[0];
                Coro.Step(routine, 1);     // angle 0 placed: the view moved
                follows = false;           // ... and now it no longer follows the rig

                var reset = new JSONClass();
                reset["mode"] = "reset";
                w.Bridge.T_CameraOp(reset);
                Coro.RunToCompletion(routine);

                JSONNode sent = w.Bridge.LastReply;
                Assert.Equal("indeterminate", sent["category"].Value);
                Assert.False(sent["content"]["viewRestored"].AsBool, sent.ToString(""));
                Assert.Contains("did not come back", sent["error"].Value);
            }
        }
    }
}
