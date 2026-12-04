// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// The fixed-point number formatter the frame trace's CSV (G-036) and the Person export's JSON
// (G-035) both write with. Moved out of FrameTrace so there is ONE: two copies of a formatter are
// two chances for one to round differently.
//
// Why not ToString("R"): G-036's final review read VaM's own Mono mscorlib, where it clones a
// NumberFormatter, builds strings and re-parses per value (~0.4 GB of garbage for a 300 s trace on
// a Boehm heap that never shrinks), and a current-culture ToString writes "1,5" on a comma-decimal
// locale. This writes into the caller's char buffer, allocates nothing per number and uses no
// culture. One instance per THREAD: its digit buffer is its own (the export's writer thread keeps
// its own instance).
//
// Keep ASCII, Mono-2.0/.NET-3.5, C#5.
using System;
using System.Globalization;

namespace VamMcp
{
    internal sealed class FixedText
    {
        static readonly long[] Pow10 =
        {
            1L, 10L, 100L, 1000L, 10000L, 100000L, 1000000L, 10000000L,
        };

        readonly char[] _digits = new char[24];

        internal void AppendLong(char[] buf, ref int n, long v)
        {
            if (v < 0) { buf[n++] = '-'; v = -v; }
            int d = 0;
            do { _digits[d++] = (char)('0' + (int)(v % 10)); v /= 10; } while (v > 0);
            while (d > 0) buf[n++] = _digits[--d];
        }

        internal static void AppendText(char[] buf, ref int n, string s)
        {
            for (int i = 0; i < s.Length; i++) buf[n++] = s[i];
        }

        /// <summary>v rounded to `places` decimals (0..7), trailing zeros dropped, no allocation.
        /// NaN and the infinities are written as such: an unreadable number never reads as 0.</summary>
        internal void AppendFixed(char[] buf, ref int n, double v, int places)
        {
            if (double.IsNaN(v)) { AppendText(buf, ref n, "NaN"); return; }
            if (double.IsPositiveInfinity(v)) { AppendText(buf, ref n, "Infinity"); return; }
            if (double.IsNegativeInfinity(v)) { AppendText(buf, ref n, "-Infinity"); return; }
            long scale = Pow10[places];
            double a = Math.Abs(v) * scale;
            if (a >= 9e17)
            {
                // Beyond a long: never a pose, a time or a vertex in a scene. Correct, and the one
                // allocation.
                AppendText(buf, ref n, v.ToString("R", CultureInfo.InvariantCulture));
                return;
            }
            long q = (long)Math.Round(a, MidpointRounding.AwayFromZero);
            if (q != 0 && v < 0) buf[n++] = '-';
            AppendLong(buf, ref n, q / scale);
            long frac = q % scale;
            if (frac == 0) return;
            buf[n++] = '.';
            int start = n;
            for (long div = scale / 10; div > 0; div /= 10)
            {
                buf[n++] = (char)('0' + (int)(frac / div % 10));
            }
            while (n > start && buf[n - 1] == '0') n--;
        }
    }
}
