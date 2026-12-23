// Unit tier for the coroutine capture path. Everything here EXECUTES the shipped bepinex sources.
//
// Three properties matter most:
//   1. one reply per request id, also after a teardown (no reply = a hub request that hangs)
//   2. the monitor UI is restored iff WE hid it (a breach = the user left without a UI, or with one
//      they had hidden)
//   3. a path outside Saves/ never becomes a write (a breach = arbitrary file write)
using System;
using System.Collections;
using System.IO;
using SimpleJSON;
using UnityEngine;
using VamMcp;

namespace VamMcp.Tests
{
    public class PathScopeTests
    {
        static string Resolve(VamWorld w, string rel) { return w.Bridge.T_ResolveUnderSaves(rel); }

        [Theory]
        [InlineData("Saves/shot.jpg")]
        [InlineData("Saves/vam_mcp/screenshots/a.jpg")]
        [InlineData("Saves\\vam_mcp\\b.jpg")]
        [InlineData("Saves/vam_mcp\\mixed.jpg")]   // both separators in one path
        public void PathsUnderSavesResolve(string rel)
        {
            using (var w = new VamWorld())
                Assert.NotNull(Resolve(w, rel));
        }

        [Theory]
        // THE POSIX BEHAVIOUR, ASSERTED FROM WINDOWS. A backslash IS a separator on Windows, so the
        // end-to-end backslash cases below would pass here even without the folding. Passing the
        // separator explicitly lets the POSIX semantics be checked on a machine that cannot produce
        // them: with sep='/', a backslash path must still come out as one the scope checks can
        // split.
        [InlineData(@"Saves\BepInEx\x.jpg", '/', "Saves/BepInEx/x.jpg")]
        [InlineData("Saves/vam_mcp/a.jpg", '/', "Saves/vam_mcp/a.jpg")]
        [InlineData(@"Saves/mixed\b.jpg", '/', "Saves/mixed/b.jpg")]
        [InlineData(@"Saves\BepInEx\x.jpg", '\\', @"Saves\BepInEx\x.jpg")]
        [InlineData("Saves/vam_mcp/a.jpg", '\\', @"Saves\vam_mcp\a.jpg")]
        public void BothSeparatorsFoldOntoThePlatformsOwn(string rel, char sep, string want)
        {
            Assert.Equal(want, VamMcpBridge.NormalizeSeparators(rel, sep));
        }

        [Theory]
        // Why both separators are folded onto one, although VaM runs only on Windows, where '/' and
        // '\' are BOTH separators. On Linux a backslash is an ordinary filename character, so
        // "Saves\BepInEx\x.jpg" is ONE filename: it neither starts with "Saves/" nor splits into
        // segments, and the excluded-directory and reserved-name checks never see "BepInEx" at all.
        // The folding makes the checks, and this test, mean the same on any host.
        [InlineData("Saves\\BepInEx\\x.jpg")]
        [InlineData("Saves\\AddonPackages\\x.jpg")]
        [InlineData("Saves\\CON.jpg")]
        [InlineData("Saves\\..\\AddonPackages\\x.jpg")]
        public void BackslashPathsGetTheSAMEScopeChecksAsForwardSlashOnes(string rel)
        {
            using (var w = new VamWorld())
                Assert.Null(Resolve(w, rel));
        }

        [Theory]
        // Prefix-boundary: a sibling directory sharing the "Saves" prefix is NOT inside it.
        [InlineData("Saves_evil/x.jpg")]
        [InlineData("Savesevil/x.jpg")]
        // Traversal out of scope, including back in via a longer route.
        [InlineData("Saves/../AddonPackages/x.jpg")]
        [InlineData("Saves/../../x.jpg")]
        [InlineData("AddonPackages/x.jpg")]
        [InlineData("BepInEx/plugins/x.jpg")]
        // The writable root itself is not a write target (matches the hub's WriteScope).
        [InlineData("Saves")]
        // Excluded trees stay excluded even when nested under Saves.
        [InlineData("Saves/AddonPackages/x.jpg")]
        [InlineData("Saves/BepInEx/x.jpg")]
        [InlineData("Saves/sub/Cache/x.jpg")]
        // Reserved DOS device stems open a DEVICE, not a file, despite looking in-scope.
        [InlineData("Saves/CON.jpg")]
        [InlineData("Saves/nul.jpg")]
        [InlineData("Saves/COM1.jpg")]
        [InlineData("Saves/lpt9")]
        public void PathsOutsideScopeOrOnDenylistAreRefused(string rel)
        {
            using (var w = new VamWorld())
                Assert.Null(Resolve(w, rel));
        }

        [Fact]
        public void ScopeCheckIsCaseInsensitiveLikeWindows()
        {
            using (var w = new VamWorld())
            {
                Assert.NotNull(Resolve(w, "saves/x.jpg"));
                Assert.Null(Resolve(w, "saves/addonpackages/x.jpg"));
            }
        }
    }

    public class TruthyTests
    {
        [Theory]
        [InlineData("true", true)]
        [InlineData("TRUE", true)]
        [InlineData(" true ", true)]
        [InlineData("1", true)]
        [InlineData("yes", true)]
        // The trap: VaM sends booleans as quoted strings, and a naive truth test reads "false" and
        // "0" as true because they are non-empty strings.
        [InlineData("false", false)]
        [InlineData("0", false)]
        [InlineData("", false)]
        public void QuotedStringBooleansAreParsedByValueNotByEmptiness(string raw, bool expected)
        {
            Assert.Equal(expected, VamMcpBridge.T_Truthy(new JSONData(raw)));
        }

        [Fact]
        public void ANullNodeIsFalse()
        {
            Assert.False(VamMcpBridge.T_Truthy(null));
        }
    }

    public class DeferredReplyTests
    {
        static IEnumerator StartedRoutine(VamWorld w)
        {
            Assert.Single(w.Bridge.Stub_StartedCoroutines);
            return w.Bridge.Stub_StartedCoroutines[0];
        }

        [Fact]
        public void DispatchDefersTheReplyAndTheCoroutineAnswersExactlyOnce()
        {
            using (var w = new VamWorld())
            {
                var args = Args.Of("path", w.SavesPath("a.jpg"));
                JSONNode immediate = w.Bridge.T_ScreenshotAsync(args, "req-1");

                Assert.True(VamMcpBridge.T_IsAsyncPending(immediate));
                Assert.Empty(w.Bridge.Replies);           // nothing sent in the dispatching frame
                Assert.True(w.Bridge.T_CaptureBusy);

                Coro.RunToCompletion(StartedRoutine(w));

                Assert.Equal(1, w.Bridge.ReplyCountFor("req-1"));
                Assert.True(w.Bridge.LastReply["ok"].AsBool, w.Bridge.LastReply.ToString(""));
                Assert.False(w.Bridge.T_CaptureBusy);      // lane released
                Assert.Equal(0, w.Bridge.T_PendingReplyCount);
                Assert.True(File.Exists(w.SavesPath("a.jpg")));
            }
        }

        [Fact]
        public void AnAbandonedCaptureIsStillAnsweredExactlyOnce()
        {
            // Unity does not reliably Dispose an abandoned coroutine's iterator, so the finally block
            // may never run. The teardown then answers what is in flight, rather than leaving the
            // hub to time out with no diagnosis.
            using (var w = new VamWorld())
            {
                w.Bridge.T_ScreenshotAsync(Args.Of("path", w.SavesPath("a.jpg")), "req-2");
                IEnumerator routine = StartedRoutine(w);
                Coro.Step(routine, 1);                     // parked mid-flight, never resumed

                w.Bridge.T_DrainPendingCaptures("test teardown");

                Assert.Equal(1, w.Bridge.ReplyCountFor("req-2"));
                Assert.False(w.Bridge.LastReply["ok"].AsBool);
                Assert.False(w.Bridge.T_CaptureBusy);
            }
        }

        [Fact]
        public void AResumedCaptureDoesNotReplyASecondTimeAfterATeardown()
        {
            // The idempotency that makes the drain safe: if the coroutine later runs anyway, its own
            // send must be a no-op, or the hub sees two responses for one request id.
            using (var w = new VamWorld())
            {
                w.Bridge.T_ScreenshotAsync(Args.Of("path", w.SavesPath("a.jpg")), "req-3");
                IEnumerator routine = StartedRoutine(w);
                Coro.Step(routine, 1);
                w.Bridge.T_DrainPendingCaptures("test teardown");
                Coro.RunToCompletion(routine);

                Assert.Equal(1, w.Bridge.ReplyCountFor("req-3"));
            }
        }

        [Fact]
        public void ATeardownAnswersEveryOutstandingReply()
        {
            using (var w = new VamWorld())
            {
                for (int i = 0; i < 4; i++) w.Bridge.T_AddPendingReply("other-" + i);

                w.Bridge.T_DrainPendingCaptures("test teardown");

                for (int i = 0; i < 4; i++) Assert.Equal(1, w.Bridge.ReplyCountFor("other-" + i));
                Assert.Equal(0, w.Bridge.T_PendingReplyCount);
            }
        }

        [Fact]
        public void ReclaimingAStuckCaptureEndsThatCaptureOnly()
        {
            // Another deferred op may be healthy: only the capture that held the lane is given up.
            using (var w = new VamWorld())
            {
                w.Bridge.T_AddPendingReply("other");
                w.Bridge.T_ScreenshotAsync(Args.Of("path", w.SavesPath("a.jpg")), "stuck");
                Coro.Step(StartedRoutine(w), 1);
                w.Bridge.T_BackdateCaptureBusy(100000);

                w.Bridge.T_ScreenshotAsync(Args.Of("path", w.SavesPath("b.jpg")), "next");

                Assert.Equal(1, w.Bridge.ReplyCountFor("stuck"));
                Assert.Equal(0, w.Bridge.ReplyCountFor("other"));
                Assert.True(w.Bridge.T_CaptureBusy);

                // The stuck one finishing after all must not free the lane the next one holds.
                Coro.RunToCompletion(w.Bridge.Stub_StartedCoroutines[0]);
                Assert.True(w.Bridge.T_CaptureBusy);
            }
        }

        [Fact]
        public void ASecondConcurrentCaptureIsRefusedAsRetriableBackpressure()
        {
            using (var w = new VamWorld())
            {
                w.Bridge.T_ScreenshotAsync(Args.Of("path", w.SavesPath("a.jpg")), "req-4");
                JSONNode second = w.Bridge.T_ScreenshotAsync(Args.Of("path", w.SavesPath("b.jpg")), "req-5");

                Assert.False(VamMcpBridge.T_IsAsyncPending(second));
                Assert.False(second["ok"].AsBool);
                Assert.Equal("queue_full", second["category"].Value);
                Assert.Single(w.Bridge.Stub_StartedCoroutines);   // the second never started a capture
            }
        }

        [Fact]
        public void AStuckCaptureLaneIsReclaimedAndReportedRatherThanDenyingForever()
        {
            // queue_full is RETRIABLE, so a permanently-stuck lane would have the hub retrying against
            // a guard that can never clear itself. Past the ceiling the lane is taken back -- loudly,
            // because a silently self-healing guard hides the bug that caused it.
            using (var w = new VamWorld())
            {
                w.Bridge.T_ScreenshotAsync(Args.Of("path", w.SavesPath("a.jpg")), "req-6");
                w.Bridge.T_BackdateCaptureBusy(120000);     // older than the 90s ceiling

                JSONNode second = w.Bridge.T_ScreenshotAsync(Args.Of("path", w.SavesPath("b.jpg")), "req-7");

                Assert.True(VamMcpBridge.T_IsAsyncPending(second));
                Assert.Contains(w.Bridge.Logger.Stub_Messages, m => m.Contains("stuck"));
                // The abandoned request was answered rather than dropped.
                Assert.Equal(1, w.Bridge.ReplyCountFor("req-6"));
            }
        }

        [Fact]
        public void AnOutOfScopePathIsRefusedSynchronouslyAndWritesNothing()
        {
            using (var w = new VamWorld())
            {
                string escape = Path.Combine(w.Root, "AddonPackages", "evil.jpg");
                JSONNode res = w.Bridge.T_ScreenshotAsync(Args.Of("path", escape), "req-8");

                Assert.False(VamMcpBridge.T_IsAsyncPending(res));
                Assert.Equal("permission_denied", res["category"].Value);
                Assert.Empty(w.Bridge.Stub_StartedCoroutines);
                Assert.False(File.Exists(escape));           // verify by effect, not by the error text
                Assert.False(w.Bridge.T_CaptureBusy);        // a refusal must not claim the lane
            }
        }

        [Fact]
        public void TheScreenshotToolRoutesThroughTheDeferredPath()
        {
            // Guards the wiring itself: if Dispatch stopped returning the sentinel, Pump would send a
            // reply AND the coroutine would send another.
            using (var w = new VamWorld())
            {
                var payload = new JSONClass();
                payload["tool"] = "screenshot";
                payload["arguments"] = Args.Of("path", w.SavesPath("a.jpg"));
                Assert.True(VamMcpBridge.T_IsAsyncPending(w.Bridge.T_Dispatch(payload, "req-9")));
            }
        }
    }

    public class MonitorUiPolicyTests
    {
        [Fact]
        public void ACleanCaptureHidesTheUiAndPutsItBack()
        {
            using (var w = new VamWorld())
            {
                w.Bridge.T_ScreenshotAsync(
                    Args.Of("path", w.SavesPath("a.jpg"), "includeUi", false), "r");
                Coro.RunToCompletion(w.Bridge.Stub_StartedCoroutines[0]);

                Assert.True(w.MonitorUiVisible);                              // restored
                Assert.True(w.Bridge.LastReply["content"]["uiHidden"].AsBool); // and it WAS hidden for the shot
            }
        }

        [Fact]
        public void AUiAlreadyHiddenByTheUserIsLeftHidden()
        {
            // HideMonitorUI silently no-ops when the UI is already hidden, so an unconditional
            // restore would turn ON the UI of a user who deliberately hid it.
            using (var w = new VamWorld())
            {
                w.HideMonitorUi();
                Assert.False(w.MonitorUiVisible);

                w.Bridge.T_ScreenshotAsync(
                    Args.Of("path", w.SavesPath("a.jpg"), "includeUi", false), "r");
                Coro.RunToCompletion(w.Bridge.Stub_StartedCoroutines[0]);

                Assert.False(w.MonitorUiVisible);   // still the user's choice, untouched
            }
        }

        [Fact]
        public void AnIncludeUiCaptureNeverTouchesTheUi()
        {
            using (var w = new VamWorld())
            {
                w.Bridge.T_ScreenshotAsync(
                    Args.Of("path", w.SavesPath("a.jpg"), "includeUi", true), "r");
                Coro.RunToCompletion(w.Bridge.Stub_StartedCoroutines[0]);

                Assert.True(w.MonitorUiVisible);
                Assert.False(w.Bridge.LastReply["content"]["uiHidden"].AsBool);
            }
        }

        [Fact]
        public void WithNoMonitorUiTheCaptureSucceedsAndReportsTheUiHidden()
        {
            // With no MonitorUI object there is nothing to hide and nothing to restore, and neither
            // may fail the capture.
            using (var w = new VamWorld())
            {
                w.Controller.MonitorUI = null;

                w.Bridge.T_ScreenshotAsync(
                    Args.Of("path", w.SavesPath("a.jpg"), "includeUi", false), "r");
                Coro.RunToCompletion(w.Bridge.Stub_StartedCoroutines[0]);

                Assert.True(w.Bridge.LastReply["ok"].AsBool);
                // MonitorUiVisible() is false when there is no UI object, so uiHidden is true:
                // VaM's monitor UI is not in the frame.
                Assert.True(w.Bridge.LastReply["content"]["uiHidden"].AsBool);
            }
        }
    }

    public class MonitorRigNormalisationTests
    {
        // VaM slides the desktop view sideways while its main HUD is open (MonitorRig.localPosition.x),
        // and zeroes it when the HUD hides. Left alone, a camera op certifies visibility at one
        // viewpoint and the capture renders from another. Every capture therefore pins the rig to the
        // canonical zero the camera ops measure at, and puts the user's value back.

        static JSONNode CaptureWith(VamWorld w, bool includeUi)
        {
            w.Bridge.T_ScreenshotAsync(
                Args.Of("path", w.SavesPath("a.jpg"), "includeUi", includeUi), "r");
            Coro.RunToCompletion(w.Bridge.Stub_StartedCoroutines[0]);
            return w.Bridge.LastReply;
        }

        [Fact]
        public void ACleanCaptureNormalisesTheRigAndPutsItBack()
        {
            using (var w = new VamWorld())
            {
                w.RigOffsetX = 0.42f;
                JSONNode reply = CaptureWith(w, includeUi: false);

                Assert.True(reply["ok"].AsBool);
                Assert.Equal(0.42f, reply["content"]["monitorRigOffsetNormalized"].AsFloat, 3);
                Assert.Equal(0.42f, w.RigOffsetX, 3);   // the user's view is exactly as they left it
            }
        }

        [Fact]
        public void ACaptureThatThrowsStillPutsTheRigAndTheUiBack()
        {
            using (var w = new VamWorld())
            {
                w.RigOffsetX = 0.42f;
                Assert.True(w.MonitorUiVisible);
                Texture2D.Stub_OnReadPixels = () => { throw new System.InvalidOperationException("no frame"); };
                try
                {
                    JSONNode reply = CaptureWith(w, includeUi: false);

                    Assert.False(reply["ok"].AsBool, reply.ToString(""));
                }
                finally { Texture2D.Stub_OnReadPixels = null; }
                Assert.Equal(0.42f, w.RigOffsetX, 3);
                Assert.True(w.MonitorUiVisible);
                Assert.False(w.Bridge.T_CaptureBusy);
            }
        }

        [Fact]
        public void APlaceReportsTheHudOffsetItsDriftCannotSee()
        {
            // The drift is measured at the canonical rig; the user's view then gets VaM's HUD
            // offset back. So the live view can sit 0.15 m from the requested position with a drift
            // of 0. The reply says both: where a clean capture renders from, and how far off the
            // live view sits.
            using (var w = new VamWorld())
            {
                StageHungCamera(w, 0.15f, new Vector3(1f, 0f, 0f));
                var args = new JSONClass();
                args["mode"] = "place";
                args["position"] = Pos(0f, 1.6f, 3f);
                args["lookAt"] = Pos(0f, 1f, 0f);
                args["auto_reset"].AsBool = false;
                JSONNode c = w.Bridge.T_CameraOp(args)["content"];

                Assert.Equal(0f, c["driftMeters"].AsFloat, 3);
                Assert.Equal(0f, c["achievedCanonical"]["x"].AsFloat, 3);
                Assert.Equal(0.15f, c["achieved"]["x"].AsFloat, 3);
                Assert.Equal(0.15f, c["hudOffsetMeters"].AsFloat, 3);
            }
        }

        /// <summary>The camera hangs under the navigation rig and the monitor rig: moving either
        /// moves it (the stub Transform has no hierarchy, so this models one). A unit of rig-local X
        /// moves the camera by `axis` in the world. ORDER MATTERS: the rig offset is set BEFORE the
        /// seam is installed, so setting it does not itself shift the camera.</summary>
        static Camera StageHungCamera(VamWorld w, float rigOffset, Vector3 axis)
        {
            Camera cam = w.StageCameraRig();
            Transform nav = w.Controller.navigationRig;
            nav.Stub_OnPositionSet = v =>
            {
                cam.transform.position = cam.transform.position + (v - nav.position);
                return v;
            };
            w.RigOffsetX = rigOffset;
            w.Controller.MonitorRig.Stub_OnLocalPositionSet = (was, now) =>
            {
                cam.transform.position = cam.transform.position + axis * (now.x - was.x);
            };
            return cam;
        }

        static JSONNode PlaceAt0(VamWorld w)
        {
            var args = new JSONClass();
            args["mode"] = "place";
            args["position"] = Pos(0f, 1.6f, 3f);
            args["lookAt"] = Pos(0f, 1f, 0f);
            args["auto_reset"].AsBool = false;
            return w.Bridge.T_CameraOp(args)["content"];
        }

        [Fact]
        public void TheHudOffsetIsAWorldDistanceNotTheSignedRigValue()
        {
            // The rig value is signed and runs along the rig's own axis (for example -0.15 on a rig
            // yawed about 180 degrees). A test with a positive offset along +X could not tell a
            // reply that echoes the rig value from one that measures the distance.
            using (var w = new VamWorld())
            {
                StageHungCamera(w, -0.15f, new Vector3(-0.6f, 0f, 0.8f));   // rotated, unit length
                JSONNode c = PlaceAt0(w);
                Assert.Equal(0.15f, c["hudOffsetMeters"].AsFloat, 3);
                Assert.Equal(0.09f, c["achieved"]["x"].AsFloat, 3);         // -0.6 * -0.15
                Assert.Equal(3f - 0.12f, c["achieved"]["z"].AsFloat, 3);    // 0.8 * -0.15
                Assert.Equal(0f, c["achievedCanonical"]["x"].AsFloat, 3);
            }
        }

        [Fact]
        public void ACanonicalRigReportsNoHudOffsetAndOnePosition()
        {
            using (var w = new VamWorld())
            {
                StageHungCamera(w, 0f, new Vector3(1f, 0f, 0f));
                JSONNode c = PlaceAt0(w);
                Assert.Equal(0f, c["hudOffsetMeters"].AsFloat, 5);
                Assert.Equal(c["achieved"]["x"].AsFloat, c["achievedCanonical"]["x"].AsFloat, 5);
            }
        }

        [Fact]
        public void GetReportsTheCanonicalPositionAndTheHudOffsetToo()
        {
            // With only the live position, the 0.15 m would be in `get`'s reply unexplained, and a
            // get-then-place of a view set by hand would land one offset away.
            using (var w = new VamWorld())
            {
                Camera cam = StageHungCamera(w, 0.15f, new Vector3(1f, 0f, 0f));
                cam.transform.position = new Vector3(1.15f, 1.6f, 3f);   // live: canonical + offset
                var args = new JSONClass();
                args["mode"] = "get";
                JSONNode c = w.Bridge.T_CameraOp(args)["content"];
                Assert.Equal(1.15f, c["position"]["x"].AsFloat, 3);
                Assert.Equal(1f, c["positionCanonical"]["x"].AsFloat, 3);
                Assert.Equal(0.15f, c["hudOffsetMeters"].AsFloat, 3);
                Assert.Equal(0.15f, w.RigOffsetX, 3);   // the user's rig is as it was
                Assert.Equal(1.15f, cam.transform.position.x, 3);
            }
        }

        static JSONClass Pos(float x, float y, float z)
        {
            var n = new JSONClass();
            n["x"].AsFloat = x; n["y"].AsFloat = y; n["z"].AsFloat = z;
            return n;
        }

        [Fact]
        public void AUiIncludedCaptureNormalisesToo()
        {
            // Otherwise a UI-visible capture sits at the offset position while the visibility report
            // that justified the framing was computed at zero -- the same mismatch, just quieter.
            using (var w = new VamWorld())
            {
                w.RigOffsetX = 0.3f;
                JSONNode reply = CaptureWith(w, includeUi: true);

                Assert.Equal(0.3f, reply["content"]["monitorRigOffsetNormalized"].AsFloat, 3);
                Assert.Equal(0.3f, w.RigOffsetX, 3);
            }
        }

        [Fact]
        public void AnAlreadyCanonicalRigIsReportedAsZeroAndLeftAlone()
        {
            // The rig is not displaced: there is no offset to remove, so nothing to report or put
            // back.
            using (var w = new VamWorld())
            {
                w.RigOffsetX = 0f;
                JSONNode reply = CaptureWith(w, includeUi: false);

                Assert.Equal(0f, reply["content"]["monitorRigOffsetNormalized"].AsFloat, 5);
                Assert.Equal(0f, w.RigOffsetX, 5);
            }
        }

        [Fact]
        public void TheRigIsAtZeroWhileTheCaptureRunsAndRestoredWhenItEnds()
        {
            // The restore lives in the coroutine's finally, so that a capture that fails does not
            // leave the user's view shifted. This one ends normally.
            using (var w = new VamWorld())
            {
                w.RigOffsetX = 0.25f;
                w.Bridge.T_ScreenshotAsync(
                    Args.Of("path", w.SavesPath("a.jpg"), "includeUi", false), "r");
                IEnumerator routine = w.Bridge.Stub_StartedCoroutines[0];
                Coro.Step(routine, 3);            // past the hide + normalise, before the capture
                Assert.Equal(0f, w.RigOffsetX, 5);  // normalised while in flight
                Coro.RunToCompletion(routine);
                Assert.Equal(0.25f, w.RigOffsetX, 3);
            }
        }

        [Fact]
        public void TheRigIsNormalisedAtTheMomentTheFrameIsRead()
        {
            // Ordering matters: the hide is what re-applies VaM's offset, so normalising BEFORE it
            // would be silently undone. Step to just before the end-of-frame read and assert zero.
            using (var w = new VamWorld())
            {
                w.RigOffsetX = 0.5f;
                w.Bridge.T_ScreenshotAsync(
                    Args.Of("path", w.SavesPath("a.jpg"), "includeUi", false, "settle", 5), "r");
                IEnumerator routine = w.Bridge.Stub_StartedCoroutines[0];
                Coro.Step(routine, 4);
                Assert.Equal(0f, w.RigOffsetX, 5);
                Assert.False(w.MonitorUiVisible);   // and the hide already happened
                Coro.RunToCompletion(routine);
            }
        }
    }

    public class CaptureReportTests
    {
        static JSONNode Capture(VamWorld w, params object[] kv)
        {
            var args = Args.Of(kv);
            w.Bridge.T_ScreenshotAsync(args, "r");
            Coro.RunToCompletion(w.Bridge.Stub_StartedCoroutines[0]);
            return w.Bridge.LastReply["content"];
        }

        [Fact]
        public void APngPathGetsPngBytesAndAJpgPathGetsJpgBytes()
        {
            // A script that decodes its capture as PNG fails the magic-byte check on JPEG bytes in
            // a .png file, gets no samples, and reports a decode failure as a render failure.
            using (var w = new VamWorld())
            {
                JSONNode png = Capture(w, "path", w.SavesPath("a.png"));
                Assert.Equal("png", png["format"].Value);
                byte[] pb = File.ReadAllBytes(w.SavesPath("a.png"));
                Assert.Equal(0x89, pb[0]);
                Assert.Equal(0x50, pb[1]);
            }
            using (var w = new VamWorld())
            {
                JSONNode jpg = Capture(w, "path", w.SavesPath("a.jpg"));
                Assert.Equal("jpg", jpg["format"].Value);
                byte[] jb = File.ReadAllBytes(w.SavesPath("a.jpg"));
                Assert.Equal(0xFF, jb[0]);
                Assert.Equal(0xD8, jb[1]);
            }
        }

        [Fact]
        public void QualityIsOmittedForPngBecauseItIsLossless()
        {
            using (var w = new VamWorld())
            {
                // scale 1.0 matters: `preview` means "this image is lossy", and a downscaled PNG
                // still is. Only a full-scale PNG is a faithful record.
                JSONNode png = Capture(w, "path", w.SavesPath("a.png"), "quality", 40, "scale", 1.0);
                Assert.Equal("", png["quality"].Value);
                Assert.False(png["preview"].AsBool);
            }
        }

        [Fact]
        public void ADownscaledPngIsStillReportedAsAPreview()
        {
            using (var w = new VamWorld())
                Assert.True(Capture(w, "path", w.SavesPath("a.png"), "scale", 0.5)["preview"].AsBool);
        }

        [Fact]
        public void ABlankBackbufferIsFlagged()
        {
            using (var w = new VamWorld())
            {
                w.MakeFrameBlank();
                Assert.True(Capture(w, "path", w.SavesPath("a.jpg"))["blankFrame"].AsBool);
            }
        }

        [Fact]
        public void AVaryingBackbufferIsNotFlagged()
        {
            // The other direction matters just as much: a guard that always fired would make every
            // capture unusable, and a test that only checked the positive case would not notice.
            using (var w = new VamWorld())
                Assert.False(Capture(w, "path", w.SavesPath("a.jpg"))["blankFrame"].AsBool);
        }

        [Fact]
        public void SquareModeReportsTheRequestedEdge()
        {
            using (var w = new VamWorld())
            {
                JSONNode c = Capture(w, "path", w.SavesPath("a.jpg"), "square", true, "size", 256);
                Assert.Equal(256, c["w"].AsInt);
                Assert.Equal(256, c["h"].AsInt);
            }
        }

        [Fact]
        public void ASquareShotReportsTheScaleItWasTakenAt()
        {
            int side;
            using (var w = new VamWorld())
            {
                JSONNode full = Capture(w, "path", w.SavesPath("a.png"), "scale", 1);
                side = System.Math.Min(full["w"].AsInt, full["h"].AsInt);
            }
            using (var w = new VamWorld())
            {
                JSONNode c = Capture(w, "path", w.SavesPath("b.png"), "square", true, "size", 64, "scale", 1);

                Assert.Equal(64f / side, c["scale"].AsFloat, 4);
                Assert.True(c["preview"].AsBool, "a shot shrunk to 64 px was not called a preview");
            }
        }

        [Theory]
        // An out-of-range size falls back to the DEFAULT (512) rather than being pinned to the
        // nearest bound -- an absurd request is treated as "you did not mean this", not as 4096.
        // The hub refuses a size outside its published range (16 to 4096) before it gets here; this
        // is the bridge's own guard, for a caller that is not the hub.
        [InlineData(5000, 512)]
        [InlineData(1, 512)]
        [InlineData(0, 512)]
        [InlineData(256, 256)]
        [InlineData(4096, 4096)]
        public void SquareSizeOutOfRangeFallsBackToTheDefault(int requested, int expected)
        {
            using (var w = new VamWorld())
            {
                JSONNode c = Capture(w, "path", w.SavesPath("a.jpg"), "square", true, "size", requested);
                Assert.Equal(expected, c["w"].AsInt);
            }
        }

        [Fact]
        public void AnOutOfRangeScaleFallsBackToTheDefaultAndQualityIsClamped()
        {
            using (var w = new VamWorld())
            {
                JSONNode c = Capture(w, "path", w.SavesPath("a.jpg"), "scale", 9.0, "quality", 900);
                Assert.Equal(0.5f, c["scale"].AsFloat);
                Assert.Equal(100, c["quality"].AsInt);
            }
        }
    }

    public class SettleTests
    {
        static IEnumerator Start(VamWorld w, params object[] kv)
        {
            w.Bridge.T_ScreenshotAsync(Args.Of(kv), "r");
            return w.Bridge.Stub_StartedCoroutines[0];
        }

        [Fact]
        public void SettleFramesCostFrames()
        {
            // Proves the flag is not decorative: more settle => strictly more frames before the reply.
            using (var w = new VamWorld())
            {
                int few = Coro.RunToCompletion(Start(w, "path", w.SavesPath("a.jpg"), "settle", 0));
                using (var w2 = new VamWorld())
                {
                    int many = Coro.RunToCompletion(Start(w2, "path", w2.SavesPath("a.jpg"), "settle", 20));
                    Assert.Equal(few + 20, many);
                }
            }
        }

        [Fact]
        public void SettleDefaultsToTwoFramesNotZero()
        {
            // Two frames let in-flight UI and animation settle. A caller that needs none says
            // settle 0.
            using (var w = new VamWorld())
            {
                int explicitZero = Coro.RunToCompletion(Start(w, "path", w.SavesPath("a.jpg"), "settle", 0));
                using (var w2 = new VamWorld())
                {
                    int defaulted = Coro.RunToCompletion(Start(w2, "path", w2.SavesPath("a.jpg")));
                    Assert.Equal(explicitZero + 2, defaulted);
                }
            }
        }

        [Fact]
        public void SettleIsClampedSoACallerCannotStallTheLane()
        {
            using (var w = new VamWorld())
            {
                int zero = Coro.RunToCompletion(Start(w, "path", w.SavesPath("a.jpg"), "settle", 0));
                using (var w2 = new VamWorld())
                {
                    int huge = Coro.RunToCompletion(
                        Start(w2, "path", w2.SavesPath("a.jpg"), "settle", 100000));
                    Assert.Equal(zero + 120, huge);   // MaxSettleFrames, not 100000
                }
            }
        }

        [Fact]
        public void ANegativeSettleIsTreatedAsZero()
        {
            using (var w = new VamWorld())
            {
                int zero = Coro.RunToCompletion(Start(w, "path", w.SavesPath("a.jpg"), "settle", 0));
                using (var w2 = new VamWorld())
                {
                    int negative = Coro.RunToCompletion(
                        Start(w2, "path", w2.SavesPath("a.jpg"), "settle", -5));
                    Assert.Equal(zero, negative);
                }
            }
        }
    }
}
