// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// G-041 part 2: one way to ask "did this code allocate?" that other threads cannot disturb.
//
// GC.GetAllocatedBytesForCurrentThread alone is NOT enough. It counts this thread's allocation
// context as `allocated - (limit - ptr)`, and when the runtime retires a part-used context (other
// threads' activity can trigger that) the unused rest is counted too. Measured 2026-11-28 with 8
// threads allocating in the process: a window that ran NO code read +1.3 .. +7.9 KB in 3-6% of
// windows, always below the 8 KB allocation quantum, often with no GC counted. A collection first
// retires every context, so the window opens with none: there is no unused rest to count, and a
// real allocation still opens a context and counts its own bytes. No tolerance is needed or used.
using System;

namespace VamMcp.Tests
{
    internal static class AllocProbe
    {
        /// <summary>The bytes THIS thread allocated while `body` ran, from an empty allocation
        /// context. `body` must be created before the call (a lambda made inside would count).</summary>
        public static long Measure(Action body)
        {
            GC.Collect();
            long before = GC.GetAllocatedBytesForCurrentThread();
            body();
            return GC.GetAllocatedBytesForCurrentThread() - before;
        }
    }
}
