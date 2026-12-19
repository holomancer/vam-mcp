// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// The `frames` op's lifecycle and its per-frame tick. Frame time is the wall clock between ticks (the
// bridge's own Stopwatch clock, which a test can stage), never deltaTime/unscaledDeltaTime.
using SimpleJSON;
using UnityEngine;
using Xunit;

namespace VamMcp.Tests
{
    public class FrameOpsTests
    {
        static JSONNode Frames(VamWorld w, params string[] kv)
        {
            var payload = new JSONClass();
            payload["tool"] = "frames";
            payload["arguments"] = Args.Of(kv);
            return w.Bridge.T_Dispatch(payload, "fr-1");
        }

        /// <summary>One frame of `frames` real frames' length (the stub clock is frameCount / 60).</summary>
        static void Tick(VamWorld w, int frames = 1)
        {
            Time.frameCount += frames;
            w.Bridge.T_FramesTick();
        }

        [Fact]
        public void StartReturnsAtOnceAndASecondStartIsRefused()
        {
            using (var w = new VamWorld())
            {
                Application.targetFrameRate = 300;
                JSONNode r = Frames(w, "mode", "start", "maxSeconds", "10");
                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.True(r["content"]["started"].AsBool);
                // A 500 FPS floor (vsync ignores targetFrameRate; >300 Hz monitors exist).
                Assert.Equal(5500, r["content"]["capacity"].AsInt);   // max(300, 500) * 10 * 1.1
                Assert.Contains("wall clock", r["content"]["meansWhat"].Value);
                Assert.Equal("precondition_failed", Frames(w, "mode", "start")["category"].Value);
            }
        }

        [Fact]
        public void CapacityFollowsAHigherTargetFrameRate()
        {
            using (var w = new VamWorld())
            {
                Application.targetFrameRate = 900;
                Assert.Equal(9900, Frames(w, "mode", "start", "maxSeconds", "10")["content"]["capacity"].AsInt);
            }
        }

        [Theory]
        [InlineData("hitchMs", "0")]
        [InlineData("hitchMs", "-5")]
        [InlineData("maxSeconds", "0")]
        [InlineData("maxSeconds", "1201")]
        public void BadBoundsAreRefused(string key, string value)
        {
            using (var w = new VamWorld())
                Assert.Equal("bad_request", Frames(w, "mode", "start", key, value)["category"].Value);
        }

        [Fact]
        public void TheFirstTickRecordsNothingAndLaterTicksTheWallClockBetweenThem()
        {
            using (var w = new VamWorld())
            {
                Frames(w, "mode", "start");
                Tick(w);            // the first tick only sets the clock
                Tick(w, 2);         // 2/60 s
                Tick(w, 30);        // 0.5 s: a hitch
                JSONNode s = Frames(w, "mode", "status")["content"];
                Assert.True(s["running"].AsBool);
                Assert.Equal(2, s["window"]["frames"].AsInt);
                Assert.Equal(500f, s["window"]["maxMs"].AsFloat, 1);
                Assert.Equal(1, s["window"]["over333Ms"].AsInt);
            }
        }

        [Fact]
        public void PerfMonStaticsAreAveraged()
        {
            using (var w = new VamWorld())
            {
                Frames(w, "mode", "start");
                Tick(w);
                MeshVR.PerfMon.totalTime = 4f;
                MeshVR.PerfMon.renderTime = 1f;
                Tick(w);
                MeshVR.PerfMon.totalTime = 6f;
                MeshVR.PerfMon.renderTime = 3f;
                Tick(w);
                JSONNode perf = Frames(w, "mode", "status")["content"]["window"]["perfMon"];
                Assert.Equal(5f, perf["totalTimeMs"].AsFloat, 3);
                Assert.Equal(2f, perf["renderTimeMs"].AsFloat, 3);
            }
        }

        [Fact]
        public void StatusWhileRunningIsCheapAndStopIsFull()
        {
            using (var w = new VamWorld())
            {
                Frames(w, "mode", "start");
                for (int i = 0; i < 20; i++) Tick(w, 1 + (i % 3));
                JSONClass running = (JSONClass)Frames(w, "mode", "status")["content"]["window"];
                Assert.False(running.HasKey("p99Ms"));
                JSONNode stopped = Frames(w, "mode", "stop")["content"];
                Assert.False(stopped["running"].AsBool);
                Assert.Equal("stopped", stopped["stopReason"].Value);
                Assert.True(((JSONClass)stopped["window"]).HasKey("p99Ms"));
                Assert.True(stopped["worstFrames"].Count > 0);
                Assert.Contains("not the frame time", stopped["units"].Value);
                Assert.True(stopped["uptimeS"].AsFloat > 0f);
                // after the run, status gives the same full report
                Assert.True(((JSONClass)Frames(w, "mode", "status")["content"]["window"]).HasKey("p99Ms"));
            }
        }

        [Fact]
        public void ItStopsItselfAtMaxSeconds()
        {
            using (var w = new VamWorld())
            {
                Frames(w, "mode", "start", "maxSeconds", "1");
                for (int i = 0; i < 80; i++) Tick(w);
                JSONNode s = Frames(w, "mode", "status")["content"];
                Assert.False(s["running"].AsBool);
                Assert.Equal("max-seconds", s["stopReason"].Value);
            }
        }

        [Fact]
        public void ItStopsItselfWhenTheHubLinkIsLost()
        {
            using (var w = new VamWorld())
            {
                Frames(w, "mode", "start");
                Tick(w);
                w.Bridge.Stub_HubConnected = false;
                Tick(w);
                Assert.Equal("link-lost", Frames(w, "mode", "status")["content"]["stopReason"].Value);
            }
        }

        [Fact]
        public void AGcInAFrameIsCounted()
        {
            using (var w = new VamWorld())
            {
                Frames(w, "mode", "start");
                Tick(w);
                System.GC.Collect(0);
                Tick(w);
                Tick(w);
                Assert.True(Frames(w, "mode", "status")["content"]["window"]["gcCollections"].AsInt >= 1);
            }
        }

        [Fact]
        public void LoadingFramesAreKeptAndCounted()
        {
            using (var w = new VamWorld())
            {
                Frames(w, "mode", "start");
                Tick(w);
                SuperController.singleton.isLoading = true;
                Tick(w);
                SuperController.singleton.isLoading = false;
                Tick(w);
                JSONNode s = Frames(w, "mode", "status")["content"];
                Assert.True(s["running"].AsBool);
                Assert.Equal(1, s["loadingFrames"].AsInt);
                Assert.Equal(2, s["window"]["frames"].AsInt);
            }
        }

        [Fact]
        public void NeverStartedSaysSo()
        {
            using (var w = new VamWorld())
            {
                Assert.True(Frames(w, "mode", "status")["content"]["noRun"].AsBool);
                Assert.True(Frames(w, "mode", "stop")["content"]["noRun"].AsBool);
            }
        }

        [Fact]
        public void AnUnknownModeIsRefused()
        {
            using (var w = new VamWorld())
                Assert.Equal("bad_request", Frames(w, "mode", "pause")["category"].Value);
        }

        [Fact]
        public void ALeaseReleaseStopSaysSo()
        {
            using (var w = new VamWorld())
            {
                Frames(w, "mode", "start");
                Tick(w); Tick(w);
                JSONNode r = Frames(w, "mode", "stop", "reason", "lease-released")["content"];
                Assert.Equal("lease-released", r["stopReason"].Value);
                Frames(w, "mode", "start");
                Assert.Equal("stopped", Frames(w, "mode", "stop", "reason", "anything")["content"]["stopReason"].Value);
            }
        }

        // ---- the frame clock, the buffer's end and the report's cost ----

        [Fact]
        public void TheFrameClockIsTheBridgesNotUnitysFloat()
        {
            // Time.realtimeSinceStartup is a float -- ~1 ms steps after a couple of hours of uptime.
            // Frame time comes from a double (Stopwatch) clock behind a seam.
            using (var w = new VamWorld())
            {
                w.Bridge.Stub_FramesClock = 10000.0;
                Frames(w, "mode", "start");
                w.Bridge.T_FramesTick();
                w.Bridge.Stub_FramesClock += 0.0031;   // a float steps ~0.98 ms here and would read 2.93
                w.Bridge.T_FramesTick();
                Assert.Equal(3.1f, Frames(w, "mode", "status")["content"]["window"]["maxMs"].AsFloat, 2);
            }
        }

        [Fact]
        public void ItStopsItselfWhenTheBufferIsFull()
        {
            using (var w = new VamWorld())
            {
                Frames(w, "mode", "start", "maxSeconds", "1");
                for (int i = 0; i < 700; i++) Tick(w, 0);   // zero-length frames: capacity first
                Assert.Equal("capacity", Frames(w, "mode", "status")["content"]["stopReason"].Value);
            }
        }

        [Fact]
        public void ATickErrorStopsTheRunOnce()
        {
            using (var w = new VamWorld())
            {
                Frames(w, "mode", "start");
                Tick(w);
                w.Bridge.T_FramesBreak();
                Tick(w);
                Tick(w);
                JSONNode s = Frames(w, "mode", "status")["content"];
                Assert.False(s["running"].AsBool);
                Assert.StartsWith("error: ", s["stopReason"].Value);
            }
        }

        [Fact]
        public void StatusWhileRunningCarriesOnlyTheSeriesTail()
        {
            // Polling status through a 20-minute run must not rebuild 1200 points each time.
            using (var w = new VamWorld())
            {
                Frames(w, "mode", "start", "maxSeconds", "60");
                Tick(w);
                for (int i = 0; i < 30; i++) Tick(w, 60);   // 30 one-second frames
                JSONNode running = Frames(w, "mode", "status")["content"];
                Assert.Equal(VamMcpBridge.FramesSeriesTail, running["series"].Count);
                // 30 one-second frames end at seconds 1..30; second 0 is the empty first point.
                Assert.Equal(31, running["seriesPoints"].AsInt);
                JSONNode stopped = Frames(w, "mode", "stop")["content"];
                Assert.Equal(31, stopped["series"].Count);
                Assert.Equal(1f, stopped["series"][1]["fps"].AsFloat, 2);
            }
        }

        [Fact]
        public void TheFinalReportIsComputedOnce()
        {
            // A long run holds hundreds of thousands of frames; a status call after the end must not
            // sort them again.
            using (var w = new VamWorld())
            {
                Frames(w, "mode", "start");
                for (int i = 0; i < 10; i++) Tick(w);
                JSONNode a = Frames(w, "mode", "stop")["content"];
                JSONNode b = Frames(w, "mode", "status")["content"];
                Assert.Same(a, b);
            }
        }

        [Fact]
        public void TheBridgeShuttingDownEndsTheRun()
        {
            using (var w = new VamWorld())
            {
                Frames(w, "mode", "start");
                Tick(w);
                w.Bridge.T_OnDestroy();
                Assert.Equal("bridge-shutdown", Frames(w, "mode", "status")["content"]["stopReason"].Value);
            }
        }

        [Fact]
        public void TheRealFrameClockIsAHighResolutionWallClockNotUnitys()
        {
            // The override above stages the clock; this pins the PRODUCTION clock: it moves with real
            // time while Unity's (the stub's frame-based) clock does not.
            using (var w = new VamWorld())
            {
                double a = w.Bridge.T_RealFramesClock();
                System.Threading.Thread.Sleep(20);
                double b = w.Bridge.T_RealFramesClock();
                Assert.True(b - a >= 0.015, "delta " + (b - a));
            }
        }

    }
}
