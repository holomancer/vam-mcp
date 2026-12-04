// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// G-035: a PNG encoder for the export's writer thread. Unity's ImageConversion.EncodeToPNG runs on
// the main thread only, and a 4096x4096 texture is seconds of zlib -- six of them is a VaM that
// stops drawing for half a minute. The main thread reads the pixels (blit to an sRGB render
// texture, ReadPixels, GetPixels32: the prototype's pipeline, so the bytes are the ones Unity's
// encoder would have had) and this side writes them.
//
// The file is what EncodeToPNG writes for an RGBA32 texture: 8-bit RGBA (colour type 6), the TOP
// row first -- Unity's texture row 0 is the BOTTOM, so PNG row r is texture row h-1-r. Each row is
// filtered Sub (1). Compression is System.IO.Compression.DeflateStream inside a zlib wrapper
// (header 0x78 0x9C, Adler-32 trailer); IDAT is streamed in 64 KB chunks, so nothing holds the
// whole compressed image. On VaM's Mono, DeflateStream needs MonoPosixHelper (shipped in
// Mono/EmbedRuntime); SelfTest is how the export finds out, before the first texture, and falls
// back to EncodeToPNG on the main thread if it cannot.
//
// Keep ASCII, Mono-2.0/.NET-3.5, C#5.
using System;
using System.IO;
using System.IO.Compression;
using UnityEngine;

namespace VamMcp
{
    internal static class PngWriter
    {
        static readonly uint[] CrcTable = MakeCrcTable();

        static uint[] MakeCrcTable()
        {
            var t = new uint[256];
            for (uint n = 0; n < 256; n++)
            {
                uint c = n;
                for (int k = 0; k < 8; k++) c = (c & 1) != 0 ? 0xEDB88320u ^ (c >> 1) : c >> 1;
                t[n] = c;
            }
            return t;
        }

        static uint Crc(uint crc, byte[] b, int off, int len)
        {
            for (int i = off; i < off + len; i++) crc = CrcTable[(crc ^ b[i]) & 0xFF] ^ (crc >> 8);
            return crc;
        }

        static void PutBE(byte[] b, int o, uint v)
        {
            b[o] = (byte)(v >> 24); b[o + 1] = (byte)(v >> 16); b[o + 2] = (byte)(v >> 8); b[o + 3] = (byte)v;
        }

        static void Chunk(Stream s, string type, byte[] data, int len)
        {
            var head = new byte[8];
            PutBE(head, 0, (uint)len);
            for (int i = 0; i < 4; i++) head[4 + i] = (byte)type[i];
            s.Write(head, 0, 8);
            if (len > 0) s.Write(data, 0, len);
            uint crc = Crc(0xFFFFFFFFu, head, 4, 4);
            crc = Crc(crc, data, 0, len) ^ 0xFFFFFFFFu;
            var tail = new byte[4];
            PutBE(tail, 0, crc);
            s.Write(tail, 0, 4);
        }

        /// <summary>Buffers what deflate writes and emits it as IDAT chunks of up to 64 KB.</summary>
        sealed class IdatStream : Stream
        {
            readonly Stream _out;
            readonly byte[] _buf = new byte[65536];
            int _n;

            internal IdatStream(Stream output) { _out = output; }

            public override void Write(byte[] buffer, int offset, int count)
            {
                while (count > 0)
                {
                    int take = Math.Min(count, _buf.Length - _n);
                    Buffer.BlockCopy(buffer, offset, _buf, _n, take);
                    _n += take; offset += take; count -= take;
                    if (_n == _buf.Length) Emit();
                }
            }

            internal void Emit()
            {
                if (_n == 0) return;
                Chunk(_out, "IDAT", _buf, _n);
                _n = 0;
            }

            public override bool CanRead { get { return false; } }
            public override bool CanSeek { get { return false; } }
            public override bool CanWrite { get { return true; } }
            public override long Length { get { throw new NotSupportedException(); } }
            public override long Position
            {
                get { throw new NotSupportedException(); }
                set { throw new NotSupportedException(); }
            }
            public override void Flush() { }
            public override int Read(byte[] buffer, int offset, int count) { throw new NotSupportedException(); }
            public override long Seek(long offset, SeekOrigin origin) { throw new NotSupportedException(); }
            public override void SetLength(long value) { throw new NotSupportedException(); }
        }

        /// <summary>Write `px` (Unity order: row 0 at the bottom, w*h entries) as a PNG.</summary>
        internal static void Write(Stream output, Color32[] px, int w, int h)
        {
            if (px == null || w <= 0 || h <= 0 || px.Length != w * h)
                throw new ArgumentException("png: " + (px == null ? 0 : px.Length) + " pixels for "
                                            + w + "x" + h);
            output.Write(new byte[] { 0x89, 0x50, 0x4E, 0x47, 0x0D, 0x0A, 0x1A, 0x0A }, 0, 8);
            var ihdr = new byte[13];
            PutBE(ihdr, 0, (uint)w);
            PutBE(ihdr, 4, (uint)h);
            ihdr[8] = 8;   // bit depth
            ihdr[9] = 6;   // RGBA
            Chunk(output, "IHDR", ihdr, 13);

            var idat = new IdatStream(output);
            idat.Write(new byte[] { 0x78, 0x9C }, 0, 2);   // zlib: deflate, 32 KB window, default level
            uint a = 1, b = 0;                              // Adler-32 of the filtered rows
            int stride = 4 * w;
            var row = new byte[stride + 1];
            using (var z = new DeflateStream(idat, CompressionMode.Compress, true))
            {
                for (int y = 0; y < h; y++)
                {
                    int src = (h - 1 - y) * w;
                    row[0] = 1;   // Sub
                    byte pr = 0, pg = 0, pb = 0, pa = 0;
                    for (int x = 0; x < w; x++)
                    {
                        Color32 c = px[src + x];
                        int o = 1 + 4 * x;
                        row[o] = (byte)(c.r - pr);
                        row[o + 1] = (byte)(c.g - pg);
                        row[o + 2] = (byte)(c.b - pb);
                        row[o + 3] = (byte)(c.a - pa);
                        pr = c.r; pg = c.g; pb = c.b; pa = c.a;
                    }
                    for (int i = 0; i < row.Length; i++)
                    {
                        a += row[i];
                        if (a >= 65521) a -= 65521;
                        b += a;
                        if (b >= 65521) b -= 65521;
                    }
                    z.Write(row, 0, row.Length);
                }
            }
            var adler = new byte[4];
            PutBE(adler, 0, (b << 16) | a);
            idat.Write(adler, 0, 4);
            idat.Emit();
            Chunk(output, "IEND", new byte[0], 0);
        }

        /// <summary>Does DeflateStream ROUND-TRIP in this runtime? 4 KB of patterned bytes are
        /// compressed and inflated back and compared, so "worker" means a compressor that was
        /// seen to work, not one that merely wrote bytes. Run on the main thread before the first
        /// texture; false (and why) sends the textures to Unity's own encoder instead.</summary>
        internal static bool SelfTest(out string why)
        {
            try
            {
                var data = new byte[4096];
                for (int i = 0; i < data.Length; i++) data[i] = (byte)((i * 31) ^ (i >> 3));
                var ms = new MemoryStream();
                using (var z = new DeflateStream(ms, CompressionMode.Compress, true))
                    z.Write(data, 0, data.Length);
                if (ms.Length == 0) { why = "deflate wrote nothing"; return false; }
                ms.Position = 0;
                var back = new byte[data.Length + 1];
                int got = 0, n;
                using (var z = new DeflateStream(ms, CompressionMode.Decompress, true))
                    while (got < back.Length && (n = z.Read(back, got, back.Length - got)) > 0) got += n;
                if (got != data.Length) { why = "deflate round trip gave " + got + " of " + data.Length + " bytes"; return false; }
                for (int i = 0; i < data.Length; i++)
                    if (back[i] != data[i]) { why = "deflate round trip differs at byte " + i; return false; }
                why = null;
                return true;
            }
            catch (Exception e)
            {
                why = e.GetType().Name + ": " + e.Message;
                return false;
            }
        }
    }
}
