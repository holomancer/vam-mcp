// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// The pure statistics core behind vam_core_frames. No Unity: frame times, PerfMon samples and GC flags
// go in; window, segment, series and worst-frame figures come out.
using SimpleJSON;
using Xunit;

namespace VamMcp.Tests
{
    public class FrameStatsTests
    {
        static readonly PerfSample P = new PerfSample(4f, 1f, 2f, 0.5f, 1.5f, 0.25f);

        static FrameStats Filled(params float[] ms)
        {
            var s = new FrameStats(1000, 50f, 60);
            float at = 0f;
            foreach (float m in ms) { at += m / 1000f; s.Add(m, false, P, at); }
            return s;
        }

        [Fact]
        public void PercentilesAreNearestRank()
        {
            var ms = new float[100];
            for (int i = 0; i < 100; i++) ms[i] = i + 1;   // 1..100 ms
            JSONNode w = Filled(ms).Window(true);
            Assert.Equal(50f, w["p50Ms"].AsFloat);
            Assert.Equal(95f, w["p95Ms"].AsFloat);
            Assert.Equal(99f, w["p99Ms"].AsFloat);
            Assert.Equal(100f, w["maxMs"].AsFloat);
            Assert.Equal(50.5f, w["meanMs"].AsFloat, 3);
            Assert.Equal(100, w["frames"].AsInt);
        }

        [Fact]
        public void OnePercentLowIsTheSlowestOnePercentsFrameRate()
        {
            var ms = new float[200];
            for (int i = 0; i < 200; i++) ms[i] = 10f;
            ms[7] = 100f; ms[150] = 50f;                   // the slowest 1% = 2 frames, 150 ms together
            JSONNode w = Filled(ms).Window(true);
            Assert.Equal(2f / 0.150f, w["low1PctFps"].AsFloat, 2);
        }

        [Fact]
        public void FpsIsFramesOverSecondsAndTheMeanPerFrameIsMacGrubersForm()
        {
            JSONNode w = Filled(10f, 20f).Window(false);
            Assert.Equal(2f / 0.030f, w["fps"].AsFloat, 2);
            Assert.Equal((100f + 50f) / 2f, w["fpsMeanPerFrame"].AsFloat, 2);
            Assert.Equal(0.030f, w["seconds"].AsFloat, 4);
        }

        [Fact]
        public void HitchesAndBucketsAreStrictlyOver()
        {
            JSONNode w = Filled(33f, 34f, 50f, 51f, 101f, 334f, 1001f).Window(false);
            Assert.Equal(6, w["over33Ms"].AsInt);
            Assert.Equal(4, w["over50Ms"].AsInt);
            Assert.Equal(3, w["over100Ms"].AsInt);
            Assert.Equal(2, w["over333Ms"].AsInt);
            Assert.Equal(1, w["over1000Ms"].AsInt);
            Assert.Equal(4, w["hitches"].AsInt);       // hitchMs 50
        }

        [Fact]
        public void PerfMonMeansAndGcCount()
        {
            var s = new FrameStats(100, 50f, 60);
            s.Add(10f, true, new PerfSample(2f, 0f, 0f, 0f, 0f, 0f), 0.01f);
            s.Add(10f, false, new PerfSample(4f, 0f, 0f, 0f, 0f, 0f), 0.02f);
            s.Add(10f, true, new PerfSample(6f, 0f, 0f, 0f, 0f, 0f), 0.03f);
            JSONNode w = s.Window(false);
            Assert.Equal(4f, w["perfMon"]["totalTimeMs"].AsFloat, 4);
            Assert.Equal(2, w["gcCollections"].AsInt);
        }

        [Fact]
        public void TheCheapWindowHasNoPercentiles()
        {
            JSONClass w = (JSONClass)Filled(10f, 20f, 30f).Window(false);
            Assert.False(w.HasKey("p50Ms"));
            Assert.False(w.HasKey("low1PctFps"));
            Assert.True(w.HasKey("maxMs"));
        }

        [Fact]
        public void TinyWindowsAreSafe()
        {
            JSONClass empty = (JSONClass)new FrameStats(10, 50f, 10).Window(true);
            Assert.Equal(0, empty["frames"].AsInt);
            Assert.False(empty.HasKey("p50Ms"));
            JSONNode one = Filled(16f).Window(true);
            Assert.Equal(16f, one["p99Ms"].AsFloat);
            Assert.Equal(1000f / 16f, one["low1PctFps"].AsFloat, 2);
        }

        [Fact]
        public void AddRefusesPastCapacity()
        {
            var s = new FrameStats(2, 50f, 10);
            Assert.True(s.Add(1f, false, P, 0.001f));
            Assert.True(s.Add(1f, false, P, 0.002f));
            Assert.False(s.Add(1f, false, P, 0.003f));
            Assert.Equal(2, s.Window(false)["frames"].AsInt);
        }

        [Fact]
        public void SegmentsCarryTheirOwnFiguresAndANewStartClosesTheOpenOne()
        {
            var s = new FrameStats(100, 50f, 60);
            s.StartSegment("Warm-up 1/2");
            s.Add(10f, false, P, 0.01f);
            s.StartSegment("Baseline 1");          // closes Warm-up 1/2
            s.Add(20f, false, P, 0.03f);
            s.Add(40f, false, P, 0.07f);
            s.EndSegment(false);
            s.Add(99f, false, P, 0.17f);           // outside any segment
            JSONArray segs = s.Segments(true);
            Assert.Equal(2, segs.Count);
            Assert.Equal("Warm-up 1/2", segs[0]["name"].Value);
            Assert.Equal(1, segs[0]["frames"].AsInt);
            Assert.Equal("Baseline 1", segs[1]["name"].Value);
            Assert.Equal(2, segs[1]["frames"].AsInt);
            Assert.Equal(40f, segs[1]["maxMs"].AsFloat);
            Assert.False(((JSONClass)segs[1]).HasKey("aborted"));
            Assert.Equal(4, s.Window(false)["frames"].AsInt);
        }

        [Fact]
        public void AnAbortedSegmentIsMarked()
        {
            var s = new FrameStats(100, 50f, 60);
            s.StartSegment("ClothSim");
            s.Add(10f, false, P, 0.01f);
            s.EndSegment(true);
            Assert.True(s.Segments(false)[0]["aborted"].AsBool);
            Assert.Equal(1, s.AbortedSegments);
            Assert.False(s.SegmentOpen);
        }

        [Fact]
        public void TheSeriesHasOnePointPerSecond()
        {
            var s = new FrameStats(100, 50f, 5);
            s.Add(10f, false, P, 0.5f);
            s.Add(60f, false, P, 0.9f);
            s.Add(20f, false, P, 1.2f);
            JSONArray series = s.Series();
            Assert.Equal(2, series.Count);
            Assert.Equal(0, series[0]["second"].AsInt);
            Assert.Equal(2, series[0]["frames"].AsInt);
            Assert.Equal(60f, series[0]["maxMs"].AsFloat);
            Assert.Equal(1, series[0]["hitches"].AsInt);
            Assert.Equal(1, series[1]["frames"].AsInt);
            // Per-point fps: frames over that second's own summed frame time.
            Assert.Equal(2f / 0.070f, series[0]["fps"].AsFloat, 2);
        }

        [Fact]
        public void TheWorstFramesSayWhenWhereAndWhetherAGcRan()
        {
            var s = new FrameStats(100, 50f, 60);
            s.StartSegment("HairSim");
            s.Add(10f, false, P, 1.0f);
            s.Add(300f, true, P, 2.0f);
            s.Add(120f, false, P, 3.0f);
            JSONArray worst = s.WorstFrames(2, 1_800_000_000.0);
            Assert.Equal(2, worst.Count);
            Assert.Equal(300f, worst[0]["ms"].AsFloat);
            Assert.True(worst[0]["gc"].AsBool);
            Assert.Equal("HairSim", worst[0]["segment"].Value);
            Assert.StartsWith("2027-01-15T08:00:02", worst[0]["utc"].Value);
            Assert.Equal(120f, worst[1]["ms"].AsFloat);
        }

        [Fact]
        public void AddingAFrameAllocatesNothing()
        {
            // The collector must not change what it measures: no allocation per frame (where a patch
            // holds the GC off, garbage would pile up for the whole window).
            var s = new FrameStats(20000, 50f, 600);
            s.StartSegment("Baseline 1");
            s.Add(10f, false, P, 0.01f);   // warm the JIT
            // AllocProbe, not the bare per-thread counter (which other threads can move).
            System.Action adds = () => { for (int i = 1; i < 10000; i++) s.Add(10f + (i % 7), (i % 50) == 0, P, i * 0.01f); };
            Assert.Equal(0, AllocProbe.Measure(adds));
        }

        [Fact]
        public void ASegmentPastTheLimitTakesNoFramesFromOrIntoTheOneBefore()
        {
            var s = new FrameStats(100, 50f, 60);
            for (int i = 0; i < FrameStats.MaxSegments; i++) Assert.True(s.StartSegment("s" + i));
            s.Add(10f, false, P, 0.01f);
            Assert.False(s.StartSegment("one too many"));
            s.Add(20f, false, P, 0.03f);
            Assert.True(s.SegmentOpen);   // so a run stopped here ends it as cut off
            s.EndSegment(true);

            JSONNode last = s.Segments(true)[FrameStats.MaxSegments - 1];
            Assert.Equal(1, last["frames"].AsInt);
            Assert.False(((JSONClass)last).HasKey("aborted"));
            Assert.Equal(1, s.SegmentsNotKept);
            Assert.Equal(1, s.AbortedSegments);   // the one cut off is the one not kept
        }

        [Fact]
        public void ALastFrameLongerThanASecondStillCountsInTheSeries()
        {
            // The window ends inside a long hitch, so its last frame lands seconds past the end.
            var s = new FrameStats(100, 50f, 2);
            s.Add(10f, false, P, 1.5f);
            s.Add(4000f, false, P, 5.5f);
            JSONArray series = s.Series();
            JSONNode last = series[series.Count - 1];
            Assert.Equal(4000f, last["maxMs"].AsFloat);
            Assert.Equal(1, last["hitches"].AsInt);
        }
    }
}
