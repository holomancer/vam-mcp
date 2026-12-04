// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// vam-mcp in-VaM wire codec: length-framed, correlation-id-multiplexed frames (mirrors src/vam_mcp/wire.py).
// Mono-2.0/.NET-3.5 safe (VaM's runtime): no ConcurrentQueue/Span; List<byte> buffer + manual big-endian
// length prefix (BitConverter is little-endian on x86, so the 4-byte length is written/read by hand).
// SimpleJSON (bundled in Assembly-CSharp) carries the payload. Keep ASCII. See BACKLOG P1-06.
using System;
using System.Collections.Generic;
using System.Text;
using SimpleJSON;

namespace VamMcp
{
    // Frame type strings MUST match wire.py FrameType exactly.
    public static class FrameType
    {
        public const string Handshake = "handshake";
        public const string Request = "request";
        public const string Response = "response";
        public const string Event = "event";
        public const string Progress = "progress";
        public const string Heartbeat = "heartbeat";
    }

    public class WireError : Exception
    {
        public WireError(string message) : base(message) { }
    }

    // One wire frame. Id is the correlation id for request/response/progress; null otherwise.
    public class Frame
    {
        public string Type;
        public string Id;
        public JSONNode Payload;

        public Frame(string type, string id, JSONNode payload)
        {
            Type = type;
            Id = id;
            Payload = payload != null ? payload : new JSONClass();
        }
    }

    public static class Wire
    {
        public const int MaxFrameBytes = 8 * 1024 * 1024; // 8 MiB cap (mirrors wire.py)

        // Serialize a frame to a length-prefixed byte[]: 4-byte big-endian length + UTF-8 JSON body.
        public static byte[] Encode(Frame frame)
        {
            var obj = new JSONClass();
            obj["type"] = frame.Type;
            if (frame.Id != null) obj["id"] = frame.Id; // omit when null (wire.py reads absent == null)
            obj["payload"] = frame.Payload != null ? frame.Payload : new JSONClass();

            byte[] raw = Encoding.UTF8.GetBytes(EscapeControlChars(obj.ToString()));
            if (raw.Length > MaxFrameBytes)
                throw new WireError("frame " + raw.Length + " bytes exceeds cap " + MaxFrameBytes);

            byte[] framed = new byte[4 + raw.Length];
            WriteBE(framed, 0, raw.Length);
            Array.Copy(raw, 0, framed, 4, raw.Length);
            return framed;
        }

        /// <summary>Final review (UI gaps) I1: VaM's SimpleJSON escapes only \\ " \b \t \n \f \r
        /// and writes every other C0 character RAW, which Python's strict json.loads rejects -- a
        /// connection-fatal WireError, so one plugin Text holding \x01 dropped the shared link.
        /// SimpleJSON already escapes \t \n \r inside strings, so any other raw C0 character can
        /// only be inside one: written as \u00XX here.</summary>
        internal static string EscapeControlChars(string json)
        {
            StringBuilder sb = null;
            for (int i = 0; i < json.Length; i++)
            {
                char c = json[i];
                if (c < 0x20 && c != '\t' && c != '\n' && c != '\r')
                {
                    if (sb == null) sb = new StringBuilder(json, 0, i, json.Length + 16);
                    sb.Append("\\u00").Append(((int)c).ToString("x2"));
                }
                else if (sb != null) sb.Append(c);
            }
            return sb != null ? sb.ToString() : json;
        }

        public static Frame Response(string id, JSONNode payload)
        {
            return new Frame(FrameType.Response, id, payload);
        }

        // P7-05: a heartbeat may carry the bridge's runtime status (fps, physicsSpeed, focused); an
        // empty payload is a heartbeat too.
        public static Frame Heartbeat(JSONClass status = null)
        {
            return new Frame(FrameType.Heartbeat, null, status ?? new JSONClass());
        }

        public static Frame Event(JSONNode payload)
        {
            return new Frame(FrameType.Event, null, payload);
        }

        static void WriteBE(byte[] buf, int offset, int value)
        {
            buf[offset] = (byte)((value >> 24) & 0xFF);
            buf[offset + 1] = (byte)((value >> 16) & 0xFF);
            buf[offset + 2] = (byte)((value >> 8) & 0xFF);
            buf[offset + 3] = (byte)(value & 0xFF);
        }
    }

    // Accumulates bytes off the socket and yields complete frames (handles partial + batched reads).
    // A WireError is connection-fatal (a length-framed stream cannot resync) - the caller drops the link.
    public class FrameReader
    {
        readonly List<byte> _buf = new List<byte>();

        public List<Frame> Feed(byte[] data, int count)
        {
            for (int i = 0; i < count; i++) _buf.Add(data[i]);
            var frames = new List<Frame>();
            while (_buf.Count >= 4)
            {
                int length = ReadBE(_buf, 0);
                if (length < 0 || length > Wire.MaxFrameBytes)
                    throw new WireError("declared frame length " + length + " exceeds cap");
                if (_buf.Count < 4 + length) break; // partial frame - wait for more bytes
                byte[] body = new byte[length];
                for (int i = 0; i < length; i++) body[i] = _buf[4 + i];
                _buf.RemoveRange(0, 4 + length);
                frames.Add(Decode(body));
            }
            return frames;
        }

        static Frame Decode(byte[] body)
        {
            JSONNode obj;
            try { obj = JSON.Parse(Encoding.UTF8.GetString(body)); }
            catch (Exception e) { throw new WireError("malformed frame: " + e.Message); }
            if (obj == null) throw new WireError("malformed frame: empty");

            string type = obj["type"].Value;
            if (string.IsNullOrEmpty(type)) throw new WireError("frame missing 'type'");
            string id = obj["id"].Value;
            if (string.IsNullOrEmpty(id)) id = null; // absent/null id (unsolicited frames)
            JSONNode payload = obj["payload"];
            return new Frame(type, id, payload);
        }

        static int ReadBE(IList<byte> buf, int offset)
        {
            return (buf[offset] << 24) | (buf[offset + 1] << 16) | (buf[offset + 2] << 8) | buf[offset + 3];
        }
    }
}
