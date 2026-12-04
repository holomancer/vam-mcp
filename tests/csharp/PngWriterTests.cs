// G-035: the export's PNG encoder. Textures are read on the main thread (blit, ReadPixels,
// GetPixels32) and encoded on the writer thread, so VaM's frame never waits for a 4k encode. The
// pixels must be exactly what Unity's EncodeToPNG would have written: 8-bit RGBA, the TOP row
// first (Unity's texture row 0 is the BOTTOM).
using System;
using System.IO;
using System.IO.Compression;
using UnityEngine;
using Xunit;

namespace VamMcp.Tests
{
    public class PngWriterTests
    {
        static uint Crc(byte[] b, int off, int len)
        {
            uint c = 0xFFFFFFFFu;
            for (int i = off; i < off + len; i++)
            {
                c ^= b[i];
                for (int k = 0; k < 8; k++) c = (c & 1) != 0 ? 0xEDB88320u ^ (c >> 1) : c >> 1;
            }
            return c ^ 0xFFFFFFFFu;
        }

        static int BE(byte[] b, int o) { return (b[o] << 24) | (b[o + 1] << 16) | (b[o + 2] << 8) | b[o + 3]; }

        /// <summary>Parse the file, check every chunk's CRC, inflate IDAT (zlib, Adler checked by
        /// ZLibStream) and undo the per-row filter; returns rows top first, RGBA.</summary>
        internal static byte[] Decode(byte[] png, out int w, out int h)
        {
            Assert.Equal(new byte[] { 0x89, 0x50, 0x4E, 0x47, 0x0D, 0x0A, 0x1A, 0x0A },
                         new ArraySegment<byte>(png, 0, 8).ToArray());
            var idat = new MemoryStream();
            w = h = 0;
            int o = 8;
            bool end = false;
            while (o < png.Length)
            {
                int len = BE(png, o);
                string type = System.Text.Encoding.ASCII.GetString(png, o + 4, 4);
                Assert.Equal((uint)BE(png, o + 8 + len), Crc(png, o + 4, len + 4));
                if (type == "IHDR")
                {
                    w = BE(png, o + 8); h = BE(png, o + 12);
                    Assert.Equal(8, png[o + 16]);   // bit depth
                    Assert.Equal(6, png[o + 17]);   // RGBA
                }
                else if (type == "IDAT") idat.Write(png, o + 8, len);
                else if (type == "IEND") end = true;
                o += 12 + len;
            }
            Assert.True(end, "no IEND");
            idat.Position = 0;
            var raw = new MemoryStream();
            using (var z = new ZLibStream(idat, CompressionMode.Decompress)) z.CopyTo(raw);
            byte[] f = raw.ToArray();
            int stride = 4 * w;
            Assert.Equal(h * (stride + 1), f.Length);
            var outp = new byte[h * stride];
            for (int y = 0; y < h; y++)
            {
                int filter = f[y * (stride + 1)];
                for (int i = 0; i < stride; i++)
                {
                    int v = f[y * (stride + 1) + 1 + i];
                    int left = i >= 4 ? outp[y * stride + i - 4] : 0;
                    int up = y > 0 ? outp[(y - 1) * stride + i] : 0;
                    if (filter == 1) v += left;
                    else if (filter == 2) v += up;
                    else Assert.Equal(0, filter);
                    outp[y * stride + i] = (byte)v;
                }
            }
            return outp;
        }

        [Fact]
        public void PixelsRoundTripWithTheTopRowFirst()
        {
            // 3 x 2, Unity order: row 0 is the BOTTOM.
            var px = new Color32[6];
            for (int i = 0; i < 6; i++) px[i] = new Color32((byte)(10 * i), (byte)(200 - i), (byte)(i * i), (byte)(255 - 3 * i));
            var ms = new MemoryStream();
            PngWriter.Write(ms, px, 3, 2);

            int w, h;
            byte[] rgba = Decode(ms.ToArray(), out w, out h);
            Assert.Equal(3, w);
            Assert.Equal(2, h);
            // PNG row 0 (top) = Unity row 1.
            for (int x = 0; x < 3; x++)
            {
                Color32 top = px[3 + x], bottom = px[x];
                Assert.Equal(new[] { top.r, top.g, top.b, top.a }, new ArraySegment<byte>(rgba, 4 * x, 4).ToArray());
                Assert.Equal(new[] { bottom.r, bottom.g, bottom.b, bottom.a },
                             new ArraySegment<byte>(rgba, 12 + 4 * x, 4).ToArray());
            }
        }

        [Fact]
        public void ALargeImageSpansSeveralIdatChunksAndStillDecodes()
        {
            const int W = 300, H = 257;
            var px = new Color32[W * H];
            var rnd = new Random(7);
            for (int i = 0; i < px.Length; i++)
                px[i] = new Color32((byte)rnd.Next(256), (byte)rnd.Next(256), (byte)rnd.Next(256), (byte)rnd.Next(256));
            var ms = new MemoryStream();
            PngWriter.Write(ms, px, W, H);
            int w, h;
            byte[] rgba = Decode(ms.ToArray(), out w, out h);
            int chunks = 0;
            byte[] png = ms.ToArray();
            for (int o = 8; o < png.Length; o += 12 + BE(png, o))
                if (System.Text.Encoding.ASCII.GetString(png, o + 4, 4) == "IDAT") chunks++;
            Assert.True(chunks > 1, "one IDAT for " + png.Length + " bytes");
            for (int y = 0; y < H; y++)
                for (int x = 0; x < W; x++)
                {
                    Color32 c = px[(H - 1 - y) * W + x];
                    int o = (y * W + x) * 4;
                    Assert.True(rgba[o] == c.r && rgba[o + 1] == c.g && rgba[o + 2] == c.b && rgba[o + 3] == c.a,
                                "pixel " + x + "," + y);
                }
        }

        [Fact]
        public void APixelCountThatDoesNotMatchIsRefused()
        {
            Assert.Throws<ArgumentException>(() => PngWriter.Write(new MemoryStream(), new Color32[5], 3, 2));
        }

        [Fact]
        public void TheSelfTestPassesWhereDeflateWorks()
        {
            string why;
            Assert.True(PngWriter.SelfTest(out why), why);
        }
    }
}
