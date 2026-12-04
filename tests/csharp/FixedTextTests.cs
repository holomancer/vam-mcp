// G-035: the fixed-point formatter, shared by the frame trace's CSV and the Person export's JSON.
// One instance per thread (its digit buffer is its own), so the export's writer thread and the
// main thread never share one.
using Xunit;

namespace VamMcp.Tests
{
    public class FixedTextTests
    {
        static string Fmt(double v, int places)
        {
            var f = new FixedText();
            var buf = new char[64];
            int n = 0;
            f.AppendFixed(buf, ref n, v, places);
            return new string(buf, 0, n);
        }

        [Theory]
        [InlineData(1.5, 6, "1.5")]
        [InlineData(-2.25, 7, "-2.25")]
        [InlineData(-0.0000004, 6, "0")]
        [InlineData(0.12345675, 7, "0.1234568")]
        [InlineData(3.0, 7, "3")]
        [InlineData(double.NaN, 7, "NaN")]
        [InlineData(double.PositiveInfinity, 7, "Infinity")]
        [InlineData(double.NegativeInfinity, 7, "-Infinity")]
        public void AppendFixedRoundsAndDropsTrailingZeros(double v, int places, string want)
        {
            Assert.Equal(want, Fmt(v, places));
        }

        [Fact]
        public void AppendLongWritesSigns()
        {
            var f = new FixedText();
            var buf = new char[32];
            int n = 0;
            f.AppendLong(buf, ref n, -1234567890123L);
            Assert.Equal("-1234567890123", new string(buf, 0, n));
        }
    }
}
