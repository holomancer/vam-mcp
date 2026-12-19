// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// The allocation probe behind the "allocates nothing" tests. It must read 0 for code that allocates
// nothing even while other threads of the process allocate (the plain per-thread counter can move
// by up to ~8 KB over a window that runs no code at all), and it must still see one small
// allocation.
using System.Collections.Generic;
using System.Threading;
using Xunit;

namespace VamMcp.Tests
{
    public class AllocProbeTests
    {
        static object _sink;

        /// <summary>Spin ~1 ms, allocating nothing.</summary>
        static void Spin()
        {
            long t0 = System.Diagnostics.Stopwatch.GetTimestamp();
            long span = System.Diagnostics.Stopwatch.Frequency / 1000;
            while (System.Diagnostics.Stopwatch.GetTimestamp() - t0 < span) { }
        }

        [Fact]
        public void OtherThreadsAllocatingDoNotMoveTheProbe()
        {
            var stop = new ManualResetEvent(false);
            var load = new List<Thread>();
            for (int t = 0; t < 8; t++)
            {
                var th = new Thread(() =>
                {
                    var keep = new List<byte[]>();
                    while (!stop.WaitOne(0))
                    {
                        keep.Add(new byte[8192]);
                        if (keep.Count > 200) keep.Clear();
                    }
                }) { IsBackground = true };
                th.Start();
                load.Add(th);
            }
            var nonZero = new List<long>();
            try
            {
                for (int i = 0; i < 400; i++)
                {
                    // Allocate OUTSIDE the window, as a test's setup does: this thread then holds a
                    // part-used allocation context when the window opens -- the state in which the
                    // plain counter goes wrong (its unused rest is counted when the runtime retires
                    // it).
                    _sink = new byte[64];
                    long bytes = AllocProbe.Measure(Spin);
                    if (bytes != 0) nonZero.Add(bytes);
                }
            }
            finally
            {
                stop.Set();
                foreach (Thread th in load) th.Join();
            }
            Assert.True(nonZero.Count == 0,
                "a window that allocates nothing read non-zero " + nonZero.Count + " times in 400: "
                + string.Join(", ", nonZero));
        }

        [Fact]
        public void TheProbeSeesOneSmallAllocation()
        {
            long bytes = AllocProbe.Measure(() => { _sink = new object(); });
            Assert.Equal(24, bytes);   // one object on a 64-bit runtime: header, method table, no fields
        }
    }
}
