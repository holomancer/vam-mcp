// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// G-036 (spec 2026-11-27 frame-trace), Task 1: the trace's row buffer and its CSV. Rows are
// preallocated (nothing allocated per frame), the path sums are per-row displacement, and the
// file is written in the INVARIANT culture -- the prototype's current-culture ToString wrote
// "1,5" on a comma-decimal Windows locale and broke every column.
using System;
using System.Globalization;
using System.IO;
using System.Threading;
using UnityEngine;
using Xunit;

namespace VamMcp.Tests
{
    public class FrameTraceTests
    {
        static readonly Quaternion Id = new Quaternion(0f, 0f, 0f, 1f);

        static Vector3 V(float x, float y, float z) { return new Vector3(x, y, z); }

        static bool Row(FrameTrace tr, int frame, double t, Vector3 s, Vector3 tg,
                        bool sAct = true, bool tAct = true)
        {
            return tr.Add(frame, t, t, s, Id, sAct, tg, Id, tAct);
        }

        static string TempFile()
        {
            return Path.Combine(Path.GetTempPath(), "vammcp_trace_" + Guid.NewGuid().ToString("N"),
                "t.csv");
        }

        [Fact]
        public void RowsArePreallocatedAndAddStopsAtCapacity()
        {
            var tr = new FrameTrace(3);
            Assert.Equal(3, tr.Capacity);
            Assert.True(Row(tr, 1, 0.0, V(0, 0, 0), V(0, 0, 0)));
            Assert.True(Row(tr, 2, 0.1, V(0, 0, 0), V(0, 0, 0)));
            Assert.True(Row(tr, 3, 0.2, V(0, 0, 0), V(0, 0, 0)));
            Assert.False(Row(tr, 4, 0.3, V(0, 0, 0), V(0, 0, 0)));
            Assert.Equal(3, tr.Rows);
            Assert.Equal(0.2, tr.Seconds, 9);
        }

        [Fact]
        public void PathSumsAddPerRowDisplacement()
        {
            var tr = new FrameTrace(8);
            Row(tr, 1, 0.0, V(0f, 0f, 0f), V(5f, 0f, 0f));
            Row(tr, 2, 0.1, V(0.1f, 0f, 0f), V(5f, 0f, 0f));
            Row(tr, 3, 0.2, V(0.3f, 0f, 0f), V(5f, 0f, 0f));
            Row(tr, 4, 0.3, V(0.3f, 0.4f, 0f), V(5f, 0f, 0f));
            Assert.Equal(0.7, tr.SourcePathM, 5);
            Assert.Equal(0.0, tr.TargetPathM, 9);
        }

        [Fact]
        public void InactiveRowsAreCounted()
        {
            var tr = new FrameTrace(8);
            Row(tr, 1, 0.0, V(0, 0, 0), V(0, 0, 0), true, false);
            Row(tr, 2, 0.1, V(0, 0, 0), V(0, 0, 0), false, false);
            Row(tr, 3, 0.2, V(0, 0, 0), V(0, 0, 0), true, true);
            Assert.Equal(1, tr.SourceInactiveRows);
            Assert.Equal(2, tr.TargetInactiveRows);
        }

        [Fact]
        public void ResetKeepsCapacityAndClearsRows()
        {
            var tr = new FrameTrace(4);
            Row(tr, 1, 0.0, V(0, 0, 0), V(0, 0, 0), false, false);
            Row(tr, 2, 0.5, V(1, 0, 0), V(1, 0, 0));
            tr.Reset();
            Assert.Equal(4, tr.Capacity);
            Assert.Equal(0, tr.Rows);
            Assert.Equal(0.0, tr.Seconds, 9);
            Assert.Equal(0.0, tr.SourcePathM, 9);
            Assert.Equal(0.0, tr.TargetPathM, 9);
            Assert.Equal(0, tr.SourceInactiveRows);
            Assert.Equal(0, tr.TargetInactiveRows);
            // the first row after a reset starts a new path: no jump from the old last pose
            Row(tr, 9, 0.0, V(7, 0, 0), V(7, 0, 0));
            Assert.Equal(0.0, tr.SourcePathM, 9);
        }

        [Fact]
        public void CsvHasTheHeaderAndOneLinePerRow()
        {
            Assert.Equal("frame,t,st,sx,sy,sz,sqx,sqy,sqz,sqw,tx,ty,tz,tqx,tqy,tqz,tqw,sact,tact",
                FrameTrace.Columns);
            var tr = new FrameTrace(4);
            tr.Add(7, 0.5, 0.125, V(1f, 2f, 3f), Id, true, V(4f, 5f, 6f), new Quaternion(0.5f, 0f, 0f, 0.25f), false);
            tr.Add(8, 0.75, 0.25, V(1f, 2f, 3f), Id, false, V(4f, -5f, 6f), Id, true);
            string path = TempFile();
            Assert.Null(tr.WriteCsv(path));
            string[] lines = File.ReadAllText(path).Split('\n');
            Assert.Equal(FrameTrace.Columns, lines[0]);
            Assert.Equal("7,0.5,0.125,1,2,3,0,0,0,1,4,5,6,0.5,0,0,0.25,1,0", lines[1]);
            Assert.Equal("8,0.75,0.25,1,2,3,0,0,0,1,4,-5,6,0,0,0,1,0,1", lines[2]);
            Assert.Equal("", lines[3]);
            Assert.Equal(4, lines.Length);
        }

        [Fact]
        public void CsvIsInvariantUnderACommaCulture()
        {
            var prev = Thread.CurrentThread.CurrentCulture;
            try
            {
                Thread.CurrentThread.CurrentCulture = new CultureInfo("de-DE");
                var tr = new FrameTrace(2);
                tr.Add(1, 0.25, 0.25, V(1.5f, 0f, 0f), Id, true, V(0f, 0f, 0f), Id, true);
                string path = TempFile();
                Assert.Null(tr.WriteCsv(path));
                string row = File.ReadAllText(path).Split('\n')[1];
                Assert.StartsWith("1,0.25,0.25,1.5,0,", row);
            }
            finally { Thread.CurrentThread.CurrentCulture = prev; }
        }

        [Fact]
        public void WriteCsvReportsAFailure()
        {
            string dir = Path.Combine(Path.GetTempPath(), "vammcp_trace_" + Guid.NewGuid().ToString("N"));
            Directory.CreateDirectory(dir);
            string blocker = Path.Combine(dir, "file");
            File.WriteAllText(blocker, "x");
            var tr = new FrameTrace(1);
            string error = tr.WriteCsv(Path.Combine(blocker, "t.csv"));
            Assert.False(string.IsNullOrEmpty(error));
        }

        [Fact]
        public void NumbersAreRoundedToFixedPlacesWithoutTrailingZeros()
        {
            // Positions to the micron, quaternion parts to 1e-7, t and st to 1e-7 s: far below what
            // a latency trace resolves, and written without one allocation per number.
            var tr = new FrameTrace(2);
            tr.Add(1, 0.123456789, 2.5, V(0.3f, -0.0000001f, 1.23456789f), new Quaternion(0.70710677f, 0f, 0f, 0.70710677f),
                   true, V(-1.5f, 0f, 100f), Id, true);
            string path = TempFile();
            Assert.Null(tr.WriteCsv(path));
            Assert.Equal("1,0.1234568,2.5,0.3,0,1.234568,0.7071068,0,0,0.7071068,-1.5,0,100,0,0,0,1,1,1",
                File.ReadAllText(path).Split('\n')[1]);
        }

        [Fact]
        public void AnUnreadableNumberIsWrittenAsNaNNeverZero()
        {
            var tr = new FrameTrace(1);
            tr.Add(1, 0.0, 0.0, V(float.NaN, float.PositiveInfinity, float.NegativeInfinity), Id, true,
                   V(0f, 0f, 0f), Id, true);
            string path = TempFile();
            Assert.Null(tr.WriteCsv(path));
            Assert.StartsWith("1,0,0,NaN,Infinity,-Infinity,", File.ReadAllText(path).Split('\n')[1]);
        }

        [Fact]
        public void WriteCsvDoesNotAllocatePerNumber()
        {
            // The final review measured VaM's Mono "R" formatter: a NumberFormatter clone, strings and
            // a re-parse per value -- ~0.4 GB of garbage for a 300 s trace on a heap that never
            // shrinks. 20,000 rows x 19 values here must stay within the writer's own buffers.
            var tr = new FrameTrace(20000);
            for (int i = 0; i < 20000; i++)
                tr.Add(i, i / 90.0, i / 90.0, V(0.123456f * i, 1.5f, -2.25f), new Quaternion(0.1f, 0.2f, 0.3f, 0.9f), true,
                       V(1f, 2f, 3f), Id, i % 2 == 0);
            string path = TempFile();
            Directory.CreateDirectory(Path.GetDirectoryName(path));
            long before = GC.GetAllocatedBytesForCurrentThread();
            Assert.Null(tr.WriteCsv(path));
            long allocated = GC.GetAllocatedBytesForCurrentThread() - before;
            Assert.True(allocated < 256 * 1024, "WriteCsv allocated " + allocated + " bytes");
        }

        [Fact]
        public void RangesArePerAxisAndPerEndpoint()
        {
            var tr = new FrameTrace(4);
            Row(tr, 1, 0.0, V(0f, 1f, 0f), V(5f, 0f, 0f));
            Row(tr, 2, 0.1, V(0.3f, 1f, -0.1f), V(5f, 0f, 0f));
            Row(tr, 3, 0.2, V(-0.1f, 1f, 0f), V(5f, 0.2f, 0f));
            Vector3 s = tr.SourceRange, t = tr.TargetRange;
            Assert.Equal(0.4f, s.x, 5);
            Assert.Equal(0f, s.y, 5);
            Assert.Equal(0.1f, s.z, 5);
            Assert.Equal(0.2f, t.y, 5);
            Assert.Equal(0f, t.x, 5);
        }

        [Fact]
        public void SummaryGivesPeakAndP90SpeedAndGaps()
        {
            // Twenty rows 0.1 s apart, the source moving 0.01 m per row (0.1 m/s), except one 0.05 m
            // row (0.5 m/s), and one 0.5 s hole between rows 6 and 7 (a hitch, the ~1 Hz kind). p90 is nearest-rank (FrameStats).
            var tr = new FrameTrace(32);
            double t = 0;
            float x = 0;
            for (int i = 0; i < 20; i++)
            {
                Row(tr, i, t, V(x, 0f, 0f), V(0f, 0f, 0f));
                t += i == 6 ? 0.5 : 0.1;
                x += i == 3 ? 0.05f : 0.01f;
            }
            TraceSummary sum = tr.Summarise();
            Assert.Equal(0.5f, sum.SourcePeakSpeed, 3);
            Assert.Equal(0.1f, sum.SourceP90Speed, 3);
            Assert.Equal(0f, sum.TargetPeakSpeed, 6);
            Assert.Equal(0.1, sum.MedianDt, 6);
            Assert.Equal(1, sum.Gaps);
            Assert.Equal(0.5, sum.MaxGap, 6);
        }

        [Fact]
        public void ASummaryOfFewerThanTwoRowsIsUnreadableNotZero()
        {
            var tr = new FrameTrace(2);
            Row(tr, 1, 0.0, V(0f, 0f, 0f), V(0f, 0f, 0f));
            TraceSummary sum = tr.Summarise();
            Assert.True(float.IsNaN(sum.SourcePeakSpeed));
            Assert.True(double.IsNaN(sum.MedianDt));
            Assert.Equal(-1, sum.Gaps);
        }

        [Fact]
        public void TheBufferSaysWhenItIsFull()
        {
            var tr = new FrameTrace(2);
            Row(tr, 1, 0.0, V(0, 0, 0), V(0, 0, 0));
            Assert.False(tr.Full);
            Row(tr, 2, 0.1, V(0, 0, 0), V(0, 0, 0));
            Assert.True(tr.Full);
        }
    }
}
